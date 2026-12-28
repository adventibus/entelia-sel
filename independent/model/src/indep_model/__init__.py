"""An independent Model executor (docs/spec/executors/model.md Part I), written from the contract and the SDK only.

One model on one OpenAI-compatible Chat Completions endpoint, fixed at creation. Its own design:

- **Handlers** read every message and decide what it means: a new call becomes a record in ``calls`` (with its answer
  at once when it needs no backend: a refusal, ``describe``, settlement), a repeat adds a reply owed, a notice
  changes a flag. They never send.
- **One state function** ``serve`` does the outside work, in this order: closes channels given back to it; finds
  attempts a lost Worker left (an attempt counted with no result: possibly landed); sends owed replies; makes each
  due attempt, **committing the attempt count before the backend call** and the answer (with ``spent``) after it;
  keeps its timer children; ends.
- **Retries** are woken by a child of its own type ``indep.model.wait`` (spawned with a time; it sends ``woke`` and
  gives its end back), so a call waiting out a passing failure holds up nothing else.
- **Unsettled calls** (classes other than ``read``) are kept in its own state, settled with ``check_effect`` and
  ``record_resolution`` through the calling end or a ``resolver``; a Model with unsettled calls does not end until
  they are settled (README §5, question 5).

The credential is named by ``target.key_env`` (an environment variable of the Worker), never kept in the state.
"""

from __future__ import annotations

import time
from typing import Any

from entelia import RetryLater, StandardExecutor, State, Unhandled, codec, handle, state
from entelia.wire import Endpoint

from . import chat, forms

RESULT_LIMIT = 255 * 1024     # the largest answer kept (model.md §9)
REQUEST_LIMIT = 1024 * 1024   # the largest request taken, as encoded; one larger is ``too_large`` (describe.sizes)
UNSETTLED_LIMIT = 64          # per calling end (tool.md §9)
RESOLVER_LIMIT = 256
MAX_WAITS = 2
SETTLEMENT = ("check_effect", "record_resolution", "resolver", "unsettled")


def now_ms() -> int:
    return int(time.time() * 1000)


def ref(e: Endpoint) -> str:
    """An end as a text key."""
    return codec.encode(e.to_json()).hex()


class ModelState(State):
    # fixed at creation (model.md §8)
    target: Any = {}                 # {endpoint: str, key_env?: str, timeout_s?: int}
    model: str = ""
    options: Any = {}                # {maxTokens?, temperature?}
    effect: str = "read"
    limits: Any = {}                 # {context_tokens?, output_tokens?, input_parts?, tools?}
    retry_s: Any = 600               # int 1..86400, or None: retrying off
    max_attempts: int = 16
    budget: Any = None
    fallback: bool = False
    manage: Endpoint | None = None
    # what changes
    spent: Any = {"tokens": 0, "priced": "0"}
    calls: list[Any] = []            # one record per (end, key)
    ends: dict[str, Any] = {}        # end text -> the end itself, for every end a call came through
    released: dict[str, int] = {}    # end text -> the lowest key not released
    resolvers: list[Any] = []        # {mine: end text, end: my end, calls: [call_id], rights: [..], asker: end text}
    waits: list[Any] = []            # {end: my end to the child, until: ms}
    seq: int = 0                     # for call ids
    stopping: bool = False
    gone: bool = False               # every end given back: terminate next
    strays: int = 0


class WaitState(State):
    parent: Endpoint | None = None
    until: int = 0


class Wait(StandardExecutor[WaitState]):
    """A timer child: sends ``{"p": "woke"}`` once its time has passed and gives its end back; ends when its
    parent gives its own end back (cancel) or after it has told."""

    type = "indep.model.wait"

    @handle()
    def other(self, ctx, message: Unhandled) -> None:
        pass   # the parent sends nothing; anything else is read and dropped

    @state
    def sleep(self, ctx) -> None:
        s = ctx.state
        p = s.parent
        if p is None or not ctx.owns(p):
            ctx.terminate()        # its end is with the parent now: nothing is left
            return
        if ctx.owns(p.dual):       # the parent gave its end back: cancelled
            ctx.close(p)
            ctx.terminate()
            return
        left = s.until - now_ms()
        if left > 0:
            raise RetryLater(min(left, 60_000), "until its time")
        ctx.send(p, codec.encode({"p": "woke"}))
        ctx.transfer(p, p)


class Model(StandardExecutor[ModelState]):
    type = "indep.model"

    # ---- creation ---------------------------------------------------------------------------------------------

    def check(self, before: Any, after: Any) -> bool:
        s = after
        fixed = ("model", "target", "options", "effect", "limits", "retry_s", "max_attempts", "budget", "fallback")
        if before is not None:
            return all(getattr(s, f) == getattr(before, f) for f in fixed) and \
                s.spent["tokens"] >= before.spent["tokens"]
        t = s.target
        if not isinstance(t, dict) or not isinstance(t.get("endpoint"), str) or \
                not t["endpoint"].startswith(("http://", "https://")) or \
                not set(t) <= {"driver", "endpoint", "key_env", "timeout_s"} or \
                t.get("driver", "openai-compatible") != "openai-compatible":
            return False
        if "@" in t["endpoint"].split("//", 1)[1].split("/", 1)[0]:
            return False            # no credential in a URL
        if "timeout_s" in t and not (forms.is_int(t["timeout_s"]) and 1 <= t["timeout_s"] <= 3600):
            return False
        if "key_env" in t and not isinstance(t["key_env"], str):
            return False
        if not (isinstance(s.model, str) and 1 <= len(s.model) <= 128):
            return False
        o = s.options
        if not isinstance(o, dict) or not set(o) <= {"maxTokens", "temperature"}:
            return False
        if "maxTokens" in o and not (forms.is_int(o["maxTokens"]) and 1 <= o["maxTokens"] <= 200_000):
            return False
        if "temperature" in o and not isinstance(o["temperature"], (int, float)):
            return False
        if s.effect not in forms.CLASSES:
            return False
        lim = s.limits
        if not isinstance(lim, dict) or not set(lim) <= {"context_tokens", "output_tokens", "input_parts", "tools"}:
            return False
        if not (s.retry_s is None or (forms.is_int(s.retry_s) and 1 <= s.retry_s <= 86_400)):
            return False
        if not (1 <= s.max_attempts <= 64):
            return False
        if not forms.budget_ok(s.budget):
            return False
        return not (s.calls or s.ends or s.stopping or s.gone or s.spent != {"tokens": 0, "priced": "0"})

    # ---- what a caller learns ---------------------------------------------------------------------------------

    def described(self, s: ModelState) -> dict:
        lim = s.limits
        revision = forms.digest({"model": s.model, "limits": lim, "options": s.options, "class": s.effect})
        return {
            "model": s.model, "context_tokens": lim.get("context_tokens"), "output_tokens": lim.get("output_tokens"),
            "input_parts": ["text", *[p for p in lim.get("input_parts", []) if p != "text"]],
            "tools": lim.get("tools", True), "streaming": False, "options": dict(s.options),
            "retry_s": s.retry_s, "max_attempts": s.max_attempts, "budget": s.budget, "spent": dict(s.spent),
            "fallback": s.fallback,
            "effects": {"class": s.effect, "repeat_safe": ["infer"] if s.effect == "read" else [], "effect_free": [],
                        "supersedable": [], "fences": [], "reconcile": False, "unresolved_limit": UNSETTLED_LIMIT,
                        "retain_results": True},
            "ops": {"infer": {"revision": revision}},
            "timed": {"retry_s": s.retry_s, "adopt_ms": None},
            "sizes": {"request_bytes": REQUEST_LIMIT, "result_bytes": RESULT_LIMIT},   # tool.md §4.3
        }

    # ---- handlers: what each message means --------------------------------------------------------------------

    @handle()
    def received(self, ctx, message: Unhandled) -> None:
        s, via = ctx.state, ctx.via
        m = message._value
        if not isinstance(m, dict):
            s.strays += 1
            return
        p = m.get("p")
        if p == "call" and "key" in m:
            self.asked(ctx, via, m.get("key"), m.get("req"))
        elif p == "stop":
            if s.manage is not None and via == s.manage and not s.stopping:
                s.stopping = True
            else:
                s.strays += 1      # read, no effect (§8)
        elif p == "release" and forms.is_int(m.get("below")):
            self.release(s, ref(via), m["below"])
        elif p == "woke":
            s.waits = [w for w in s.waits if Endpoint.from_json(w["end"]) != via]
        else:
            s.strays += 1

    @staticmethod
    def release(s: ModelState, end: str, below: int) -> None:
        if below <= s.released.get(end, 0):
            return
        s.released[end] = below
        s.calls = [c for c in s.calls if not (c["end"] == end and forms.is_int(c["key"]) and c["key"] < below
                                              and c["status"] == "done" and not c.get("unsettled"))]

    @staticmethod
    def recorded(rec: dict, out: dict) -> None:
        rec.update({"status": "done", "out": out, "req_body": None})
        rec["owe"] += 1

    def asked(self, ctx, via: Endpoint, key: Any, req: Any) -> None:
        s = ctx.state
        end = ref(via)
        s.ends.setdefault(end, via.to_json())
        if not forms.good_key(key):
            s.strays += 1           # no key to answer under
            return
        ident = forms.identity(req) if isinstance(req, dict) else req
        dig = forms.digest(ident)
        for rec in s.calls:
            if rec["end"] == end and rec["key"] == key and rec["status"] != "once":
                if rec["digest"] != dig:
                    self.once(s, end, key, req, {"refused": "conflict"})
                elif rec["status"] == "done":
                    rec["owe"] += 1             # the recorded answer again, nothing sent
                else:
                    rec["more"] += 1            # answered with the first, once it is recorded
                return
        if forms.is_int(key) and key < s.released.get(end, 0):
            self.once(s, end, key, req, {"refused": "released"})
            return
        rec = {"end": end, "key": key, "req": req, "digest": dig, "status": "new", "owe": 0, "more": 0, "out": None,
               "req_body": None}
        s.calls.append(rec)
        op = req.get("op") if isinstance(req, dict) else None
        if not isinstance(op, str):
            return self.recorded(rec, {"refused": "bad_request"})
        if len(codec.encode(req)) > REQUEST_LIMIT:              # a fixed limit of one message (tool.md §5)
            return self.recorded(rec, {"refused": "too_large"})
        if s.manage is not None and via == s.manage:
            return self.recorded(rec, {"ok": self.described(s)} if op == "describe" else {"refused": "not_permitted"})
        resolver = next((r for r in s.resolvers if r["mine"] == end), None)
        if resolver is not None:
            if op not in SETTLEMENT:
                return self.recorded(rec, {"refused": "not_permitted"})
            return self.recorded(rec, self.settle(s, op, req, resolver, None))
        if s.stopping and not (s.effect != "read" and op in ("check_effect", "record_resolution", "unsettled")):
            return self.recorded(rec, {"refused": "ending"})
        if op == "describe":
            return self.recorded(rec, {"ok": self.described(s)})
        if op in SETTLEMENT:
            if s.effect == "read":
                return self.recorded(rec, {"refused": "unknown_call"})
            return self.recorded(rec, self.settle(s, op, req, None, end))
        if op != "infer":
            return self.recorded(rec, {"refused": "unknown_op"})
        why = forms.infer_error(req, s.retry_s, s.limits)
        if why:
            return self.recorded(rec, {"refused": why})
        if s.effect != "read" and sum(1 for c in s.calls if c["end"] == end and c.get("unsettled")) >= UNSETTLED_LIMIT:
            return self.recorded(rec, {"refused": "unresolved_effects"})
        rec.update({"req_body": req, "attempts": 0, "since": None, "next": None, "inflight": False,
                    "last": "unavailable", "landed": False, "class": None, "wait_s": req.get("wait_s")})

    @staticmethod
    def once(s: ModelState, end: str, key: Any, req: Any, out: dict) -> None:
        """An answer recorded nowhere (a conflict, a released key): sent once."""
        s.calls.append({"end": end, "key": key, "req": req, "digest": None, "status": "once", "owe": 1, "more": 0,
                        "out": out, "req_body": None})

    # ---- settlement (tool.md §4.2), local ---------------------------------------------------------------------

    def settle(self, s: ModelState, op: str, req: dict, resolver: dict | None, end: str | None) -> dict:
        def mine(cid: Any) -> dict | None:
            if not isinstance(cid, str) or (resolver is not None and cid not in resolver["calls"]):
                return None
            return next((c for c in s.calls if c.get("call_id") == cid and (resolver is not None or c["end"] == end)),
                        None)

        if op == "unsettled":
            limit = req.get("limit", 64)
            if not forms.is_int(limit) or not 1 <= limit <= 64 or not isinstance(req.get("cursor", ""), str):
                return {"refused": "bad_request"}
            open_ = sorted((c for c in s.calls if c.get("unsettled") and
                            (c["call_id"] in resolver["calls"] if resolver else c["end"] == end)),
                           key=lambda c: (c["since"], c["call_id"]))
            if req.get("cursor"):
                open_ = [c for c in open_ if f"{c['since']:015d}:{c['call_id']}" > req["cursor"]]
            page = open_[:limit]
            out: dict = {"calls": [{"call_id": c["call_id"], "key": c["key"], "op": "infer", "since": c["since"]}
                                   for c in page]}
            if len(open_) > limit:
                out["next"] = f"{page[-1]['since']:015d}:{page[-1]['call_id']}"
            return {"ok": out}
        if op == "check_effect":
            if resolver is not None and "check" not in resolver["rights"]:
                return {"refused": "not_permitted"}
            c = mine(req.get("call_id"))
            if c is None:
                return {"refused": "unknown_call"}
            d = req.get("disposition")
            if d not in forms.DISPOSITIONS or ("by" in req) != (d == "superseded"):
                return {"refused": "bad_request"}
            return {"ok": self.judged(c, d)}
        if op == "record_resolution":
            if resolver is not None and "settle" not in resolver["rights"]:
                return {"refused": "not_permitted"}
            c = mine(req.get("call_id"))
            if c is None:
                return {"refused": "unknown_call"}
            r = req.get("resolution")
            if not forms.resolution_ok(r, c["call_id"]):
                return {"refused": "bad_request"}
            if c.get("resolution") is not None:
                if c["resolution"]["resolution_id"] == r["resolution_id"]:
                    return {"ok": {"recorded": r["resolution_id"]}}
                return {"refused": "already_resolved"}
            judged = self.judged(c, r["disposition"])
            if not judged["allowed"]:
                return {"refused": {"why": "disallowed", "cause": judged["why"]}}
            c["resolution"], c["unsettled"] = r, False
            c["out"] = {"ok": {"resolved": "happened"}}   # the call asked again is answered so (tool.md §5)
            return {"ok": {"recorded": r["resolution_id"]}}
        # resolver
        calls, rights = req.get("calls"), req.get("rights")
        if not (isinstance(calls, list) and calls and all(isinstance(x, str) for x in calls)
                and len(set(calls)) == len(calls) and isinstance(rights, list) and rights
                and all(x in ("check", "settle") for x in rights) and len(set(rights)) == len(rights)):
            return {"refused": "bad_request"}
        if resolver is not None and not set(rights) <= set(resolver["rights"]):
            return {"refused": "not_permitted"}
        for cid in calls:
            c = mine(cid)
            if c is None or not c.get("unsettled"):
                return {"refused": "unknown_call"}
        asker = resolver["mine"] if resolver else end
        if any(r["asker"] == asker and set(calls) <= set(r["calls"]) and set(rights) <= set(r["rights"])
               for r in s.resolvers):
            return {"refused": "already_given"}
        if len(s.resolvers) >= RESOLVER_LIMIT:
            return {"refused": "too_many_resolvers"}
        # the end is made by ``serve`` (a duplicate is a channel operation), which writes the answer
        return {"make_resolver": {"calls": calls, "rights": rights, "asker": asker}}

    @staticmethod
    def judged(c: dict, d: str) -> dict:
        at = now_ms()
        if c.get("resolution") is not None:
            return {"allowed": False, "why": "already_resolved", "fenced": None, "at": at, "resolution": c["resolution"]}
        if not c.get("unsettled"):
            return {"allowed": False, "why": "not_uncertain", "fenced": None, "at": at}
        if d == "happened":       # an unsettled inference gave no answer: no result was received or kept (C4)
            return {"allowed": True, "basis": "statement", "fenced": None, "at": at, "kept": False}
        if d == "not_happened":   # no fence: nothing proves it can no longer land
            return {"allowed": False, "why": "may_still_complete", "fenced": None, "at": at}
        return {"allowed": False, "why": "not_superseding", "fenced": None, "at": at}

    # ---- the state function -----------------------------------------------------------------------------------

    @state
    def serve(self, ctx) -> None:
        """Waits for: messages, and its timer children's ``woke``. Sends: replies, resolver ends, timer spawns and
        give-backs, and in the end every end back. Stays here; ends when everything is given back."""
        s = ctx.state
        if s.gone:
            self.give_back_all(ctx)
            if not ctx.view.endpoints:
                ctx.terminate()
            return
        self.close_given_back(ctx)
        self.make_resolvers(ctx)
        self.count_lost(ctx)
        self.send_owed(ctx)
        if s.stopping:
            self.end_waiting(ctx)
        for rec in self.due(s):
            self.attempt(ctx, rec)
        if s.stopping:
            self.ending(ctx)
            return
        self.plan_waits(ctx)

    # ---- upkeep ------------------------------------------------------------------------------------------------

    def close_given_back(self, ctx) -> None:
        """A channel whose two ends it holds (a caller gave its end back, a timer child told, a resolver came
        back): closed, with its records; an unsettled call stays, for a resolver to settle."""
        s = ctx.state
        held = set(ctx.view.endpoints)
        for e in sorted(held, key=Endpoint.sort_key):
            if e.sign != "+" or e.dual not in held or ctx.view.unread(e) or ctx.view.unread(e.dual):
                continue
            ctx.close(e)
            gone = {ref(e), ref(e.dual)}
            s.calls = [c for c in s.calls if c["end"] not in gone or c.get("unsettled")]
            for c in s.calls:
                if c["end"] in gone:
                    c["owe"] = c["more"] = 0
            s.waits = [w for w in s.waits if ref(Endpoint.from_json(w["end"])) not in gone]
            s.resolvers = [r for r in s.resolvers if r["mine"] not in gone]
            for g in gone:
                s.ends.pop(g, None)
                s.released.pop(g, None)
            if s.manage is not None and ref(s.manage) in gone:
                s.manage = None

    def make_resolvers(self, ctx) -> None:
        s = ctx.state
        for rec in s.calls:
            out = rec.get("out")
            if rec["status"] == "done" and isinstance(out, dict) and "make_resolver" in out:
                want = out["make_resolver"]
                mine = ctx.duplicate(Endpoint.from_json(s.ends[rec["end"]]))
                s.resolvers.append({"mine": ref(mine), "end": mine.to_json(), **want})
                s.ends[ref(mine)] = mine.to_json()
                rec["out"] = {"ok": {"ep": mine.dual.to_json()}}
        for r in list(s.resolvers):   # a resolver whose calls are all settled goes back by itself
            if not any(c.get("unsettled") and c.get("call_id") in r["calls"] for c in s.calls):
                e = Endpoint.from_json(r["end"])
                if ctx.owns(e) and not ctx.owns(e.dual):
                    ctx.transfer(e, e)
                s.resolvers.remove(r)
                s.ends.pop(r["mine"], None)

    def count_lost(self, ctx) -> None:
        """An attempt counted with no result committed was made by a Worker that is gone: it counts, and it may
        have landed unless its recorded class is ``read``."""
        s = ctx.state
        for rec in s.calls:
            if rec.get("inflight"):
                rec["inflight"] = False
                self.after_failure(s, rec, "unavailable", landed=rec["class"] != "read")

    def send_owed(self, ctx) -> None:
        s = ctx.state
        for rec in s.calls:
            if rec["status"] in ("done", "once"):
                self.reply(ctx, rec)
        s.calls = [c for c in s.calls if c["status"] != "once"]

    def reply(self, ctx, rec: dict) -> None:
        s = ctx.state
        n = rec["owe"] + rec["more"]
        e = Endpoint.from_json(s.ends[rec["end"]]) if rec["end"] in s.ends else None
        if n and e is not None and ctx.owns(e):
            for _ in range(n):
                ctx.send(e, codec.encode({"p": "reply", "key": rec["key"], "req": rec["req"], "out": rec["out"]}))
        rec["owe"] = rec["more"] = 0

    # ---- attempts ----------------------------------------------------------------------------------------------

    @staticmethod
    def due(s: ModelState) -> list[dict]:
        t = now_ms()
        return sorted((c for c in s.calls if c["status"] == "new" and c.get("req_body") is not None
                       and (c["next"] is None or c["next"] <= t)),
                      key=lambda c: (c["since"] or 0, c["end"], str(c["key"])))

    @staticmethod
    def bound_ms(s: ModelState, rec: dict) -> int | None:
        if s.retry_s is None:
            return None
        return (s.retry_s if rec["wait_s"] is None else min(s.retry_s, rec["wait_s"])) * 1000

    def attempt(self, ctx, rec: dict) -> None:
        """One backend attempt of one call: its count committed first, then the answer or the next time."""
        s = ctx.state
        t = now_ms()
        if rec["attempts"]:
            bound = self.bound_ms(s, rec)
            if s.stopping:
                return self.answer(ctx, self.give_up(rec, "ending"))
            if bound is None or t - rec["since"] >= bound or rec["attempts"] >= s.max_attempts:
                return self.answer(ctx, self.give_up(rec, rec["last"]))
        if forms.reached(s.budget, s.spent):
            if rec["landed"]:
                return self.answer(ctx, self.give_up(rec, rec["last"]))
            return self.answer(ctx, self.done_with(rec, {"refused": "budget_exhausted"}))
        if not rec["attempts"]:
            rec["since"], rec["class"] = t, s.effect      # recorded at the first attempt, never changed
            if rec["class"] != "read":
                s.seq += 1
                rec["call_id"] = f"m{s.seq}"
        rec["attempts"] += 1
        rec["inflight"], rec["next"] = True, None
        ctx.commit()                                     # the attempt counts from here, whatever follows
        failure = None
        try:
            out = {"ok": chat.infer(s.target, s.model, s.options, rec["req_body"])}
        except chat.Rejected as e:
            out = {"refused": e.kind}
        except chat.NotSent:
            out, failure = None, ("unavailable", False)
        except chat.RateLimited:
            out, failure = None, ("rate_limited", False)
        except chat.Lost:
            out, failure = None, ("unavailable", rec["class"] != "read")
        except Exception:   # noqa: BLE001 — sent, and the answer cannot be read
            rec["inflight"] = False
            if rec["class"] == "read":
                return self.answer(ctx, self.done_with(rec, {"refused": "bad_response"}))
            rec["landed"] = True
            return self.answer(ctx, self.uncertain(rec))
        rec["inflight"] = False
        if out is None:
            self.after_failure(s, rec, *failure)
            if rec["status"] == "done":
                self.answer(ctx, rec)
            else:
                ctx.commit()
            return
        if "ok" in out:
            s.spent = forms.spend(s.budget, s.spent, out["ok"].get("usage"))
            out = self.fit(rec, out)
        self.answer(ctx, self.done_with(rec, out))

    def after_failure(self, s: ModelState, rec: dict, last: str, landed: bool) -> None:
        """A passing failure: tried again later within the bound, or given up now."""
        rec["last"] = last
        rec["landed"] = rec["landed"] or landed
        if rec["landed"] and rec["class"] in ("nonrepeatable", "deduplicated"):
            self.uncertain(rec)        # never attempted again after a possible landing
            return
        t = now_ms()
        bound = self.bound_ms(s, rec)
        if s.stopping:
            self.give_up(rec, "ending")
        elif bound is None or rec["attempts"] >= s.max_attempts or t - rec["since"] >= bound:
            self.give_up(rec, last)
        else:
            rec["next"] = t + min(max(t - rec["since"], 1000), 60_000)

    @staticmethod
    def fit(rec: dict, out: dict) -> dict:
        n = len(codec.encode(out))
        if n <= RESULT_LIMIT:
            return out
        if rec["class"] == "read":
            return {"refused": f"result_too_large: {n} bytes"}
        return {"ok": {"truncated": True, "bytes": n}}

    @staticmethod
    def done_with(rec: dict, out: dict) -> dict:
        rec["owe"] += 1
        rec.update({"status": "done", "out": out, "req_body": None, "next": None})
        return rec

    def uncertain(self, rec: dict) -> dict:
        if rec["class"] == "read":       # a read Model never answers uncertain
            return self.done_with(rec, {"refused": "unavailable"})
        rec["unsettled"], rec["resolution"] = True, None
        return self.done_with(rec, {"uncertain": {"call_id": rec["call_id"]}})

    def give_up(self, rec: dict, last: str) -> dict:
        """At the bound: ``rate_limited`` after a 429, else ``unavailable`` for read and ``uncertain`` once an
        attempt may have landed; ``ending`` after ``Stop`` with nothing landed."""
        if rec["landed"] and rec["class"] != "read":
            return self.uncertain(rec)
        return self.done_with(rec, {"refused": last})

    def answer(self, ctx, rec: dict) -> None:
        """The answer of one call, committed with its replies."""
        self.reply(ctx, rec)
        ctx.commit()

    # ---- timers ------------------------------------------------------------------------------------------------

    def plan_waits(self, ctx) -> None:
        """A timer child that wakes it by the earliest next attempt; at most ``MAX_WAITS`` tracked."""
        s = ctx.state
        dues = [c["next"] for c in s.calls if c["status"] == "new" and c.get("next") is not None]
        if not dues:
            return
        first = min(dues)
        if any(w["until"] <= first for w in s.waits):
            return
        if len(s.waits) >= MAX_WAITS:
            self.cancel(ctx, max(s.waits, key=lambda w: w["until"]))
        mine = ctx.spawn(Wait, lambda child: WaitState(parent=child, until=first))
        s.waits.append({"end": mine.to_json(), "until": first})

    @staticmethod
    def cancel(ctx, w: dict) -> None:
        e = Endpoint.from_json(w["end"])
        if ctx.owns(e) and not ctx.owns(e.dual):
            ctx.transfer(e, e)
        ctx.state.waits.remove(w)

    # ---- ending ------------------------------------------------------------------------------------------------

    def end_waiting(self, ctx) -> None:
        """After ``Stop``: a call waiting out a passing failure is answered at once."""
        for rec in ctx.state.calls:
            if rec["status"] == "new" and rec.get("req_body") is not None and rec["attempts"]:
                self.answer(ctx, self.give_up(rec, "ending"))

    def ending(self, ctx) -> None:
        """Every timer given back; then, once no call is open or unsettled, every end given back."""
        s = ctx.state
        for w in list(s.waits):
            self.cancel(ctx, w)
        if any(c["status"] == "new" or c.get("unsettled") for c in s.calls):
            return
        self.give_back_all(ctx)
        s.gone = True

    @staticmethod
    def give_back_all(ctx) -> None:
        held = set(ctx.view.endpoints)
        for e in sorted(held, key=Endpoint.sort_key):
            if e.dual in held:
                if e.sign == "+":
                    ctx.close(e)
            else:
                ctx.transfer(e, e)
