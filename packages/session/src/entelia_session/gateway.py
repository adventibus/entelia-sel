"""The user-facing gateway (docs/spec/user-api.md §3): outside the model, it never commits, never
holds a right, never uses the Admin API. It authenticates users with its identity provider, mints
short-lived ingress assertions, submits inputs to the ``sessions`` alias and to each session's
User executor, and answers from ``U``'s committed data (K4 egress) only what is visible to the
authenticated user (SEL21.4).

Configuration (JSON): ``engine`` (server URL), ``alias_dir`` (the server's external token
directory), ``assertion_key_file``, and the identity provider: ``oidc`` (``oidc.py``: ID tokens of an
OpenID Connect issuer) or ``users_file`` (``{bearer token: principal}``: the local one); optionally ``policy`` (the same
``Allow`` as the Workers': a request the User executor would not admit is answered 403 at once
instead of staying unknown; ``U`` enforces it regardless).

Visible (SEL7.3 egress, SEL21.4): a session is visible to its principal and to the principals it
recorded a delegation for; a request's status and result to the principal and to the principal
who made it; prompts to the principal and to delegates whose scope covers ``respond``. A prompt is
named by its channel ι, never by a position.
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote

import httpx
from entelia import codec
from entelia.wire import Payload
from entelia_std import authz, bounds, decimals, effects, lock
from entelia_std import protocol as P

from . import lanes as L
from .oidc import Oidc
from .state import Phase, Prompt, SessionState, Stage, most, observation, prompt_id, prompt_of, settled_for_release

KEY = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def visible_prompt(p: Prompt, principal: str) -> bool:
    """``Visible`` (R7): shown to a user U's own policy admits (``allowed``) and the question does
    (``mayObserve``: its ``observers``, by default its responders)."""
    return principal in p.allowed and P.may_observe({"responders": p.responders, "observers": p.observers}, principal)


def result_view(out: dict | None) -> dict | None:
    """An Agent's last answer also gives ``U`` the channels to settle its unknown effects: not the user's concern."""
    ok = out.get("ok") if isinstance(out, dict) else None
    return {"ok": {k: v for k, v in ok.items() if k != "resolvers"}} if isinstance(ok, dict) and "resolvers" in ok else out


def request_view(x: SessionState, seq: str, principal: str) -> dict:
    """What ``principal`` is shown of request ``seq``: its ``status``; its ``result`` once done (``own``:
    U's own answer, not a task result); and, apart from it, for a response with no result, its
    ``observation`` of a settled question. A resolution is shown only to the question's observers,
    and to the responder who gave it."""
    r = x.requests[seq]
    p = prompt_of(x, r.prompt) if r.op == "respond" else None
    may = p is None or visible_prompt(p, principal)
    seen = observation(x, r)
    if seen is not None and not may:
        seen = {"status": seen["status"]}
    return {"status": r.status.value,
            **({"result": result_view(r.out)} if r.status is Stage.DONE and (may or r.by == principal) else {}),
            **({"own": True} if r.own else {}),
            **({"observation": seen} if seen is not None else {})}


log = logging.getLogger("entelia_session")


class OtherFormat(Exception):
    """The system's states are of a format this code does not read (docs/operations/formats.md): nothing is
    answered from them, and nothing is submitted."""

    def __init__(self, why: dict) -> None:
        super().__init__(lock.told(why))
        self.why = why


class Gateway:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.http = httpx.Client(base_url=cfg["engine"], timeout=30)
        self.alias_dir = Path(cfg["alias_dir"])
        self.identity = authz.LocalIdentity(cfg)  # the assertions it issues
        self.policy = authz.policy(cfg)  # the backend the deployment binds, the same as the Workers'
        self.tokens: dict[str, str] = {}
        self.lock = threading.Lock()
        self.gone: tuple[int, set[str]] = (-1, set())  # generation, its sessions known to have ended
        self.oidc = Oidc(cfg["oidc"]) if cfg.get("oidc") else None
        self.streams: dict[str, list[dict]] = {}  # session → its last deltas, in memory only (never stored)
        self.stream_seq: dict[str, int] = {}  # session → the next delta's sequence number (never reused)
        self.stream_known: dict[str, float] = {}  # session → when its existence was last read from the Engine
        self.stream_last: dict[str, float] = {}  # session → when its last delta came
        self._stream_key: tuple[str | None, float] | None = None  # the key and when it was read (stream_key)
        self.stream_swept = time.monotonic()
        self.stream_cv = threading.Condition()
        # finding #10: bounded requests (body size, how many at once)
        self.max_body = int(cfg.get("max_body_bytes", 1 << 20))
        self.slots = threading.BoundedSemaphore(int(cfg.get("max_concurrent_requests", 64)))
        # session.md §9 (C1): the bound on inputs reaching the Session Provider and each User Session is this
        # gateway's. Per client, at most ``max_pending_inputs`` inputs not yet seen taken (no commit of their
        # executor since they were submitted); the rest are refused here (429), never stored by an executor.
        self.max_pending = int(cfg.get("max_pending_inputs", 16))
        self.pending: dict[str, list[tuple[str, int]]] = {}    # principal → [(alias, its journal length then)]
        self.journal: dict[str, int] = {}                       # alias → the journal length last read
        self.aliases: dict[str, str] = {}                       # session → its alias, from the Provider's record

    # ---- identity ------------------------------------------------------------------------------

    def principal(self, bearer: str | None) -> str | None:
        """The configured identity provider's answer: OIDC (``oidc``) or the local users file."""
        if not bearer:
            return None
        if self.oidc is not None:
            return self.oidc.principal(bearer)
        users = json.loads(Path(self.cfg["users_file"]).read_text())
        return users.get(bearer)

    # ---- External API --------------------------------------------------------------------------

    def alias_token(self, alias: str) -> str:
        with self.lock:
            if alias not in self.tokens:
                token = secrets.token_hex(16)
                part = self.alias_dir / f".{alias}.part"
                fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # a bearer: owner-only
                with os.fdopen(fd, "w") as f:
                    f.write(token)
                part.replace(self.alias_dir / alias)
                self.tokens[alias] = token
            return self.tokens[alias]

    def forget_alias(self, alias: str) -> None:
        """The token of an alias the Engine does not know (no such session, or one gone) is
        dropped again: asking about made-up ids leaves nothing behind (F.3 audit)."""
        with self.lock:
            self.tokens.pop(alias, None)
            (self.alias_dir / alias).unlink(missing_ok=True)

    def submit(self, alias: str, body: dict, generation: int | None = None) -> int:
        """Stores an input for ``alias``. With ``generation`` it is fenced (Engine E-09): refused
        (409) in the transaction that would store it if the generation has changed, and never taken
        after a restore (request-identity.md §5)."""
        raw = base64.b64encode(decimals.dumps(body).encode()).decode()
        r = self.http.post(f"/v1/external/{alias}/inputs",
                           json={"input": raw, **({"expected_generation": generation} if generation is not None else {})},
                           headers={"Authorization": f"Bearer {self.alias_token(alias)}"})
        return r.status_code

    def data(self, alias: str) -> tuple[dict, Any] | None:
        r = self.http.get(f"/v1/external/{alias}/data",
                          headers={"Authorization": f"Bearer {self.alias_token(alias)}"})
        # no executor bound to it (404), or it has ended (410: a session that ended itself once
        # every request was released): the token is not kept
        if r.status_code in (404, 410) and alias != "sessions":
            self.forget_alias(alias)
            with self.lock:                 # its inputs were taken or never will be: none waits any more (C1)
                for principal, mine in list(self.pending.items()):
                    self.pending[principal] = [(a, n) for a, n in mine if a != alias]
        if r.status_code != 200:
            return None
        body = r.json()
        with self.lock:
            self.journal[alias] = max(self.journal.get(alias, 0), body["journal_length"])
        decoded = codec.decode_typed(Payload.from_json(body["data"]))
        why = lock.unreadable(*decoded) if decoded else None
        if why:
            raise OtherFormat(why)
        return ({"generation": body["generation"], "journal_length": body["journal_length"]},
                decoded if decoded else None)

    def admit(self, principal: str, alias: str) -> bool:
        """C1: whether ``principal`` may submit another input now: fewer than ``max_pending_inputs`` of its inputs
        are not yet seen taken (their executor has not committed since)."""
        with self.lock:
            mine = [(a, n) for a, n in self.pending.get(principal, []) if self.journal.get(a, 0) <= n]
            self.pending[principal] = mine
            return len(mine) < self.max_pending

    def submitted(self, principal: str, alias: str) -> None:
        with self.lock:
            self.pending.setdefault(principal, []).append((alias, self.journal.get(alias, 0)))

    def alias_of(self, sid: str) -> str | None:
        """The session's alias (``session.<id>-<n>``, session.md §7), read from the Session Provider's record before
        the session is used; once known it never changes. A record that has left the Provider's list is found by the
        token file this gateway wrote for its alias."""
        if not re.fullmatch(r"[a-z0-9]{8,32}", sid):
            return None
        if sid in self.aliases:
            return self.aliases[sid]
        got = self.data("sessions")
        record = (got[1][1].get("sessions") or {}).get(sid) if got and got[1] and got[1][0] == "std.sessions" else None
        alias = record.get("alias") if isinstance(record, dict) else None
        if not isinstance(alias, str):
            found = sorted(f.name for f in self.alias_dir.glob(f"session.{sid}-*") if re.fullmatch(rf"session\.{sid}-[0-9a-z]+", f.name))
            alias = found[0] if len(found) == 1 else None
        if alias is not None:
            self.aliases[sid] = alias
        return alias

    def allowed(self, principal: str, op: str) -> bool:
        """``Allow(principal, session:<op>)`` from the gateway's policy: the same backend and the same
        deny-by-default as the executors (``entelia_std.authz``)."""
        return self.policy.allow(principal, f"session:{op}")

    @staticmethod
    def delegated(x: SessionState, principal: str, op: str | None = None) -> bool:
        return any(d.to == principal and (op is None or op in d.scope) for d in x.delegations)

    @classmethod
    def acts(cls, x: SessionState, principal: str, op: str) -> bool:
        """The principal, or a delegate whose scope names ``op`` (R7; ``U`` checks it again)."""
        return principal == x.principal or cls.delegated(x, principal, op)

    def session_state(self, sid: str, principal: str) -> tuple[dict, SessionState] | None:
        """``U``'s state if the session is visible to the principal, else ``None``."""
        alias = self.alias_of(sid)
        if alias is None:
            return None
        got = self.data(alias)  # an unbound alias answers 404: nothing
        if got is None or got[1] is None:
            return None
        meta, (t, value) = got
        x = SessionState.from_value(value) if t == "std.session" else None
        # the alias is trusted only for the User executor of this session (user-api.md §2.2)
        if t == "std.session" and not isinstance(x, SessionState):
            raise RuntimeError(f"{alias} holds no state of std.session")
        if x is None or x.session != sid or x.alias != alias:
            return None
        if x.principal != principal and not self.delegated(x, principal):
            return None
        return meta, x

    # ---- operations (user-api.md §3) ---------------------------------------------------------------

    def create_session(self, principal: str) -> tuple[int, dict]:
        if not self.policy.allow(principal, "createSession"):  # the Provider refuses it regardless
            return 403, {"error": "forbidden"}
        got = self.data("sessions")  # of a format this code reads, or nothing is submitted
        x = got[1][1] if got and got[1] and got[1][0] == "std.sessions" and isinstance(got[1][1], dict) else {}
        if self.full(x):
            return 429, {"error": "no_room", "held": x.get("held_count", 0), "open": x.get("open_count", 0)}
        if not self.admit(principal, "sessions"):
            return 429, {"error": "too_many_inputs"}
        sid = secrets.token_hex(8)
        assertion = self.identity.mint(principal, "sessions", session=sid)
        status = self.submit("sessions", {"op": "createSession", "session": sid, "assertion": assertion})
        if status in (200, 201, 202):
            self.submitted(principal, "sessions")
            return 202, {"session": sid}
        return 502, {"error": "submit_failed"}

    @staticmethod
    def full(x: dict) -> bool:
        """The Provider would refuse a new session now (§5, A7, C1): ``max_open`` sessions are being made or are
        returning what they obtained, or held records and the places reserved for clean-up fill ``keep_held``."""
        lim = {"max_open": 64, "keep_held": 16, **(x.get("limits") or {})}
        owes = any(v.get("kind") == "provisioned" and v.get("end") is not None for v in x.get("services") or [] if isinstance(v, dict))
        return x.get("open_count", 0) >= lim["max_open"] or owes and x.get("held_count", 0) + x.get("held_reserved", 0) >= lim["keep_held"]

    def acknowledge(self, principal: str, sid: str) -> tuple[int, dict]:
        """A7 (session.md §4.1): the operator takes over what a failed creation left unconfirmed (``held``). The
        Provider checks the operator's right again, and takes it only for a ``held`` record with no end call out."""
        if not self.policy.allow(principal, "sessions:acknowledge"):
            return 403, {"error": "forbidden"}
        got = self.data("sessions")
        x = got[1][1] if got and got[1] and got[1][0] == "std.sessions" and isinstance(got[1][1], dict) else {}
        record = (x.get("sessions") or {}).get(sid)
        if not isinstance(record, dict) or not record.get("held"):
            return 409, {"error": "not_held"}
        if sid in (x.get("making") or {}):
            return 409, {"error": "end_call_out"}
        if not self.admit(principal, "sessions"):
            return 429, {"error": "too_many_inputs"}
        status = self.submit("sessions", {"op": "acknowledge", "session": sid, "assertion": self.identity.mint(principal, "sessions")})
        if status in (200, 201, 202):
            self.submitted(principal, "sessions")
            return 202, {"session": sid}
        return 502, {"error": "submit_failed"}

    def get_me(self, principal: str) -> tuple[int, dict]:
        """Who the credential names, and their folder in the Workspace (the standard definition's
        scope for a principal)."""
        return 200, {"principal": principal, "home": f"/users/{principal}/.entelia"}

    def list_sessions(self, principal: str) -> tuple[int, dict]:
        """The caller's own sessions that still exist, from the Session Provider's record. A
        session delegated to the caller is not listed: its principal names it to them. A session
        found gone is not read again in the same generation (a restore can bring it back)."""
        got = self.data("sessions")
        if got is None or got[1] is None:
            return 503, {"error": "unavailable"}
        meta, (t, x) = got
        if t != "std.sessions" or not isinstance(x, dict):
            return 503, {"error": "unavailable"}
        if self.gone[0] != meta["generation"]:
            self.gone = (meta["generation"], set())
        gone, out = self.gone[1], []
        for sid, v in sorted(x.get("sessions", {}).items()):
            if v.get("principal") != principal or v.get("status") in ("denied", "failed") or sid in gone:
                continue
            if isinstance(v.get("alias"), str):
                self.aliases.setdefault(sid, v["alias"])
            if v["status"] != "created":  # still being made
                out.append({"session": sid, "ready": False, "ended": False})
                continue
            live = self.session_state(sid, principal)
            if live is not None:
                ended = live[1].phase is not Phase.OPEN
                out.append({"session": sid, "ready": not ended, "ended": ended})
            elif self.ended(sid):
                gone.add(sid)
            else:  # made, and not exposed yet
                out.append({"session": sid, "ready": False, "ended": False})
        return 200, {"sessions": out, "held": x.get("held_count", 0), "open": x.get("open_count", 0), **meta}

    def ended(self, sid: str) -> bool:
        """The session's User executor existed and has ended (410); not "not exposed yet" (404)."""
        alias = self.alias_of(sid)
        if alias is None:
            return False
        r = self.http.get(f"/v1/external/{alias}/data", headers={"Authorization": f"Bearer {self.alias_token(alias)}"})
        if r.status_code in (404, 410):
            self.forget_alias(alias)
        return r.status_code == 410

    def get_session(self, principal: str, sid: str) -> tuple[int, dict]:
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        x = got[1]
        ended = x.phase is not Phase.OPEN  # its end admitted: it takes no new work (kept to answer it)
        # each conversation's record (A8: a stopped target's ending result is looked up here), to its principal
        conversations = {n: {"status": c.status, **({"once": True} if c.once else {}), **({"stopping": True} if c.stopping else {}),
                             **({"ended": x.leftovers[n]} if n in x.leftovers else {})}
                         for n, c in sorted(x.conversations.items())} if principal == x.principal else {}
        return 200, {"ready": not ended, "ended": ended, "alias": x.alias, "conversations": conversations, **got[0]}

    # ---- lanes and numbered requests (request-identity.md §4) -------------------------------------

    def limits(self, x: SessionState) -> dict[str, int]:
        """The session's committed limits (session.md §9), as its User Session reads them."""
        return L.limits(x.limits, self.cfg)

    @staticmethod
    def lane_view(lane_id: str, ln: L.Lane, requests: dict) -> dict:
        held = [r.seq for r in requests.values() if r.lane == lane_id]
        return {"lane": lane_id, "owner": ln.owner, "kind": ln.kind, "from": ln.start, "low": ln.low, "to": ln.to, "open": ln.open,
                "next": max(held) + 1 if held else ln.low}

    def get_lanes(self, principal: str, sid: str) -> tuple[int, dict]:
        """``next_seq`` and the caller's lanes (the principal sees all), with the generation."""
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        meta, x = got
        lanes = [self.lane_view(i, ln, x.requests) for i, ln in sorted(x.lanes.items())
                 if principal in (ln.owner, x.principal)]
        return 200, {"next_seq": x.next_seq, "lanes": lanes, **meta}

    @staticmethod
    def fenced(body: dict, meta: dict) -> tuple[int, dict] | None:
        """Every mutating call names the generation it was decided in: missing, 400; another one
        than the session's now, 409 (an early answer; the Engine checks it again when storing)."""
        g = body.get("generation")
        if not isinstance(g, int) or isinstance(g, bool):
            return 400, {"error": "generation_required"}
        if g != meta["generation"]:
            return 409, {"error": "generation_changed", "generation": meta["generation"]}
        return None

    def put_lane(self, principal: str, sid: str, lane_id: str, body: dict) -> tuple[int, dict]:
        """R2: a reserve fenced by ``at``; 200 once committed (a repeat of a granted reserve)."""
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        meta, x = got
        refused = self.fenced(body, meta)
        if refused is not None:
            return refused
        at, kind = body.get("at"), body.get("kind", "work")
        if not L.LANE_ID.fullmatch(lane_id) or kind not in L.KINDS or not isinstance(at, int) or isinstance(at, bool):
            return 400, {"error": "bad_request"}
        if not self.allowed(principal, "reserve") or not self.acts(x, principal, "reserve"):
            return 403, {"error": "forbidden"}
        ln = x.lanes.get(lane_id)
        if ln is not None:
            if ln.owner != principal or ln.kind != kind:
                return 409, {"error": "lane"}
            if ln.start != at:
                return 409, {"error": "stale"}
            return 200, {**self.lane_view(lane_id, ln, x.requests), **meta}
        if at != x.next_seq:
            return 409, {"error": "stale", "next_seq": x.next_seq}
        lim, mine = self.limits(x), [ln for ln in x.lanes.values() if ln.owner == principal]
        if kind == "work" and (sum(ln.open and ln.kind == "work" for ln in mine) >= lim["open_work_lanes"]
                               or sum(ln.kind == "work" for ln in x.lanes.values()) >= lim["work_lanes"]):
            return 429, {"error": "lanes"}
        return self.send(principal, sid, {"op": "reserve", "lane": lane_id, "at": at, "kind": kind}, meta,
                         {"lane": lane_id})

    def close_lane(self, principal: str, sid: str, lane_id: str, body: dict) -> tuple[int, dict]:
        """R10: ``lane_close``, by the lane's owner or the principal. Not a conversation's close."""
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        meta, x = got
        refused = self.fenced(body, meta)
        if refused is not None:
            return refused
        ln = x.lanes.get(lane_id)
        if ln is None or principal not in (ln.owner, x.principal):
            return 409, {"error": "lane"}
        if not self.allowed(principal, "lane_close") or not self.acts(x, principal, "lane_close"):
            return 403, {"error": "forbidden"}
        return self.send(principal, sid, {"op": "lane_close", "lane": lane_id}, meta, {"lane": lane_id})

    def send(self, principal: str, sid: str, value: dict, meta: dict, answer: dict) -> tuple[int, dict]:
        alias = self.alias_of(sid)
        if alias is None:
            return 404, {"error": "unknown_session"}
        if not self.admit(principal, alias):
            return 429, {"error": "too_many_inputs"}  # C1: refused here, never stored by U
        status = self.submit(alias, {**value, "assertion": self.identity.mint(principal, alias)}, meta["generation"])
        if status == 409:
            return 409, {"error": "generation_changed"}
        if status in (200, 201, 202):
            self.submitted(principal, alias)
            return 202, answer
        return 502, {"error": "submit_failed"}

    def release_lane(self, principal: str, meta: dict, x: SessionState, sid: str, body: dict) -> tuple[int, dict]:
        """R4: the lane's owner or the principal; settled entries under ``below`` only."""
        lane_id, below = body.get("lane"), body.get("below")
        ln = x.lanes.get(lane_id) if isinstance(lane_id, str) else None
        if ln is None or principal not in (ln.owner, x.principal):
            return 409, {"error": "lane"}
        if not isinstance(below, int) or isinstance(below, bool) or below > ln.to:
            return 400, {"error": "bad_request"}
        if below <= ln.low:
            return 200, {"lane": lane_id, "low": ln.low}
        if any(r.lane == lane_id and r.seq < below and not settled_for_release(x, r)
               for r in x.requests.values()):
            return 409, {"error": "unsettled"}
        if not self.allowed(principal, "release") or not self.acts(x, principal, "release"):
            return 403, {"error": "forbidden"}
        return self.send(principal, sid, {"op": "release", "lane": lane_id, "below": below}, meta, {"lane": lane_id})

    def post_request(self, principal: str, sid: str, body: dict) -> tuple[int, dict]:
        """A numbered request (R3) or a release (R4), fenced by the client's generation."""
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        meta, x = got
        seq, op = body.get("seq"), body.get("op")
        if op != "release" and (not isinstance(seq, int) or isinstance(seq, bool)):
            return 400, {"error": "seq_required"}  # R6: nothing submitted
        refused = self.fenced(body, meta)
        if refused is not None:
            return refused
        if op == "release":
            return self.release_lane(principal, meta, x, sid, body)
        assert isinstance(seq, int)  # checked above for every op but release
        lane = body.get("lane")
        ln = x.lanes.get(lane) if isinstance(lane, str) else None
        if ln is None or ln.owner != principal or seq >= ln.to or seq < ln.start \
                or ln.kind != L.kind_of(op):
            return 409, {"error": "lane"}
        if seq < ln.low:
            return 409, {"error": "released"}  # never sent again (U refuses it too)
        if not ln.open:
            return 409, {"error": "closed"}
        if x.phase is not Phase.OPEN and op not in ("respond", "end"):
            return 409, {"error": "ended"}  # R9: after end no new work; stop and close have nothing to do
        key = body.get("key")
        if key is not None and (not isinstance(key, str) or not KEY.match(key)):
            return 400, {"error": "bad_key"}
        if not self.allowed(principal, str(op)) or not self.acts(x, principal, str(op)):
            return 403, {"error": "forbidden"}
        if op == "delegate" and isinstance(body.get("to"), str) \
                and not self.policy.allow(principal, "delegate-to:" + body["to"]):
            return 403, {"error": "forbidden"}  # U refuses it regardless
        value = {k: v for k, v in body.items() if k not in ("assertion", "generation")}
        if not bounds.representable(value):  # text that is not Unicode, or nested too deep: never committed
            return 400, {"error": "bad_request"}
        if bounds.size(value) > most(op, self.cfg):
            return 413, {"error": "too_large", "max_bytes": most(op, self.cfg)}
        if str(seq) not in x.requests and not self.room(x, value):  # a retry needs none
            return 429, {"error": "quota"}  # R9: nothing submitted; a release frees room
        return self.send(principal, sid, value, meta, {"seq": seq})

    def room(self, x: SessionState, value: dict) -> bool:
        """R9, answered early from the session's committed state (``U`` decides when it takes the
        input): work stops the headroom below the limits, control may use the rest, the session's
        first ``end`` always passes. ``session_limits`` is the same deployment setting the Workers
        read."""
        if value["op"] == "end" and x.phase is Phase.OPEN:
            return True
        return L.room(x.requests, bounds.size(x.to_value()), value, x.limits, self.cfg)

    def get_request(self, principal: str, sid: str, lane_id: str, seq_text: str) -> tuple[int, dict]:
        """A request's status, named by its lane (a restore can hand the same numbers to another
        lane). ``unknown`` whenever the lane does not exist, does not hold the seq, or the caller may
        not see it; ``retired`` below the lane's ``low``. Neither means "not executed"."""
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        meta, x = got
        ln = x.lanes.get(lane_id)
        seq = int(seq_text) if seq_text.isdigit() else None
        r = x.requests.get(seq_text) if seq is not None else None
        visible = principal == x.principal or (ln is not None and ln.owner == principal)
        if ln is None or seq is None or not visible or not ln.start <= seq < ln.to:
            return 200, {"status": "unknown", **meta}
        if r is not None and r.lane == lane_id:
            status = {**request_view(x, seq_text, principal),
                      **({"conversation": r.conversation} if r.conversation is not None else {}),
                      **({"conflict": True} if seq_text in x.conflicts else {})}
        elif seq < ln.low:
            status = {"status": "retired"}
        elif L.marked(ln, seq):  # R9: U had no room for it; nothing was done, and it may be sent again
            status = {"status": "refused", "reason": "quota"}
        else:
            status = {"status": "unknown"}
        return 200, {**status, **meta}

    def get_prompts(self, principal: str, sid: str) -> tuple[int, dict]:
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        meta, x = got
        if principal != x.principal and not (self.delegated(x, principal, "respond")
                                                and self.allowed(principal, "respond")):
            return 200, {"prompts": [], **meta}
        # R6, R7 (interaction-lifecycle.md): ``U``'s committed mirror, each prompt to the users who
        # may observe it: allowed by U's policy when U took it, and by the question. ``pending`` is "not resolved as of U's last read";
        # ``resolved`` is always the service's committed resolution; ``withdrawn``: its asker is gone
        prompts = [{"prompt": prompt_id(p.iota), "kind": p.kind, "conversation": p.conversation,
                    "question": p.question, **(p.about or {}), **({"choices": p.choices} if p.choices is not None else {}),
                    "status": p.status,
                    **({"answer": p.answer, "by": p.by} if p.status == "resolved" else {})}
                   for p in x.prompts if visible_prompt(p, principal)]
        return 200, {"prompts": prompts, **meta}

    def get_effects(self, principal: str, sid: str) -> tuple[int, dict]:
        """External effects (external-effects.md X3, X4), for the principal and a delegate granted
        ``resolve``. ``unresolved``: the session's effects answered ``uncertain``, as of ``U``'s last
        read; ``resolvable``: its Agent is there to decide, or gave ``U`` the channel to settle it. ``effects_abandoned``: what the operator's last reconciliation found of this session's
        effects after a restore; None if this gateway has no ledger to ask."""
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        meta, x = got
        if not self.acts(x, principal, "resolve"):
            return 403, {"error": "forbidden"}
        open_ = {c for c, v in x.conversations.items() if v.status == "open"}
        unresolved = [{"call_id": e.call_id, "conversation": e.conversation, "tool": e.tool, "req": e.req,
                       "resolvable": e.call_id is not None and e.decision is None and (e.conversation in open_ or e.end is not None)}
                      for e in x.effects]
        return 200, {"unresolved": unresolved, "effects_abandoned": self.abandoned(sid), **meta}

    def abandoned(self, sid: str) -> list[dict] | None:
        try:
            return effects.abandoned(effects.ledger(self.cfg), sid)
        except effects.Unusable:
            return None

    # ---- HTTP ------------------------------------------------------------------------------------

    def oauth_callback(self, query: str) -> tuple[int, dict]:
        """The OAuth redirect (mcp-oauth.md, approved 2026-12-14): the code is exchanged here, and
        the tokens stored in the vault the Workers share. Nothing is committed and nothing logged.
        The user then answers the Agent's prompt, and the Agent asks Auth again. The ``state`` is
        the binding: one use, recorded with its principal when the authorization began."""
        from urllib.parse import parse_qs
        from entelia_std import oauth
        q = {k: v[0] for k, v in parse_qs(query).items()}
        if "error" in q:
            return 400, {"error": "authorization_refused"}
        try:
            oauth.complete(self.cfg, q.get("state", ""), q.get("code", ""))
        except (oauth.OAuthError, httpx.HTTPError):
            return 400, {"error": "authorization_failed"}
        return 200, {"ok": "authorized: return to the conversation and answer 'done'"}

    # ---- streamed output (stream.py): not committed, kept in memory, relayed to the principal ----

    STREAM_KEEP = 2000  # deltas kept per session (older ones dropped: a reader behind them is told)
    STREAM_RECHECK_S = 5.0  # how long a session's existence, read for a delta, is taken as known
    STREAM_IDLE_S = 600.0  # a session without a delta this long loses its buffered deltas
    STREAM_SWEEP_S = 60.0  # how often idle sessions are looked for

    def session_exists(self, sid: str) -> bool:
        alias = self.alias_of(sid)
        got = self.data(alias) if alias is not None else None
        return got is not None and got[1] is not None and got[1][0] == "std.session" and got[1][1].get("session") == sid

    def stream_sweep(self) -> None:
        """Finding #10: the stream state stays bounded by the live, recently active sessions. An idle
        session's buffered deltas go: a reader behind them is told the gap, as for any dropped
        delta. An ended session's sequence goes too. It can post no delta any more, so its numbers
        are never reused."""
        now = time.monotonic()
        if now - self.stream_swept < self.STREAM_SWEEP_S:
            return
        self.stream_swept = now
        with self.stream_cv:
            idle = [sid for sid, t in self.stream_last.items() if now - t > self.STREAM_IDLE_S]
        for sid in idle:
            ended = not self.session_exists(sid)
            with self.stream_cv:
                if now - self.stream_last.get(sid, now) <= self.STREAM_IDLE_S:
                    continue  # a delta came meanwhile
                self.streams.pop(sid, None)
                self.stream_known.pop(sid, None)
                self.stream_last.pop(sid, None)
                if ended:
                    self.stream_seq.pop(sid, None)

    STREAM_KEY_S = 30.0

    def stream_key(self, credentials: Any) -> str | None:
        """``stream_key`` from the credential store, read again at most every ``STREAM_KEY_S``
        (F.3 audit: not at every delta, one store read or OpenBao round trip each). A delta whose
        credential the cached key does not verify has the key read again (at most once a second),
        so a rotated key is in use at its first delta."""
        now = time.monotonic()
        cached = getattr(self, "_stream_key", None)
        if cached is None or now - cached[1] > self.STREAM_KEY_S:
            cached = self._stream_key = (credentials.secret("stream_key", self.cfg), now)
        return cached[0]

    def stream_post(self, bearer: str | None, body: dict) -> tuple[int, dict]:
        """A Model Worker's delta: its credential is the HMAC of the reference under ``stream_key``,
        and the reference is the one this session's U gives its Agents."""
        from entelia_std import credentials, stream
        ref, key = body.get("ref"), self.stream_key(credentials)
        sid = stream.session_of(ref)
        # a session is only named by a text reference: isinstance(ref, str) holds whenever sid is not None
        if key and sid is not None and isinstance(ref, str) and bearer and not hmac.compare_digest(bearer, stream.credential(key, ref)) \
                and (read := self._stream_key) is not None and time.monotonic() - read[1] > 1.0:  # perhaps rotated: read again, once a second at most
            self._stream_key = None
            key = self.stream_key(credentials)
        if not key or sid is None or not isinstance(ref, str) or not bearer or not hmac.compare_digest(bearer, stream.credential(key, ref)):
            return 401, {"error": "unauthorized"}
        self.stream_sweep()
        if time.monotonic() - self.stream_known.get(sid, -1e9) > self.STREAM_RECHECK_S:
            # the session read from the Engine at most every few seconds, not at every delta
            if not self.session_exists(sid):
                return 404, {"error": "unknown_session"}
            self.stream_known[sid] = time.monotonic()
        event = {"conversation": stream.conversation_of(ref), **{k: body[k] for k in ("turn", "n", "delta", "end", "attempt", "abandoned")
                                                                  if k in body}}  # model.md §6: an attempt's mark, its abandonment
        with self.stream_cv:
            seq = self.stream_seq.get(sid, 0)
            self.stream_seq[sid] = seq + 1
            events = self.streams.setdefault(sid, [])
            events.append({"id": seq, **event, "committed": False})
            self.stream_last[sid] = time.monotonic()
            del events[:-self.STREAM_KEEP]
            self.stream_cv.notify_all()
        return 202, {}

    def stream_events(self, principal: str, sid: str, start: int, wait_s: float) -> list[dict] | None:
        """The session's deltas whose sequence number is ``start`` or later, waiting up to
        ``wait_s`` for one; None if the session is not the principal's. Numbers are never reused.
        When deltas from ``start`` were dropped (the buffer keeps the last ``STREAM_KEEP``), the
        first event is a ``gap`` naming the missing range: the client reads the committed history
        for it (deltas are not committed) and goes on from ``next``."""
        if self.session_state(sid, principal) is None:
            return None
        with self.stream_cv:
            self.stream_cv.wait_for(lambda: self.stream_seq.get(sid, 0) > start, timeout=wait_s)
            events = self.streams.get(sid, [])
            kept = [e for e in events if e["id"] >= start]
            first = events[0]["id"] if events else self.stream_seq.get(sid, 0)
            gap = [{"id": start, "gap": {"from": start, "to": first}, "next": first, "committed": False}] \
                if start < first else []
            return gap + kept

    def route(self, method: str, path: str, bearer: str | None, body: dict) -> tuple[int, dict]:
        path, _, query = path.partition("?")
        if method == "GET" and path == "/v1/oauth/callback":  # the browser's redirect: no bearer
            return self.oauth_callback(query)
        if method == "POST" and path == "/v1/streams":  # a Model Worker's delta (its own credential)
            return self.stream_post(bearer, body)
        principal = self.principal(bearer)
        if principal is None:
            return 401, {"error": "unauthorized"}
        if method == "GET" and path == "/v1/me":
            return self.get_me(principal)
        parts = [p for p in path.split("/") if p]
        if parts[:2] != ["v1", "sessions"]:
            return 404, {"error": "not_found"}
        rest = parts[2:]
        if method == "POST" and rest == []:
            return self.create_session(principal)
        if method == "GET" and rest == []:
            return self.list_sessions(principal)
        if method == "GET" and len(rest) == 1:
            return self.get_session(principal, rest[0])
        if method == "POST" and len(rest) == 2 and rest[1] == "acknowledge":
            return self.acknowledge(principal, rest[0])
        if method == "POST" and len(rest) == 2 and rest[1] == "requests":
            return self.post_request(principal, rest[0], {**body, "op": body.get("op", "task")})
        if method == "GET" and len(rest) == 2 and rest[1] == "lanes":
            return self.get_lanes(principal, rest[0])
        if method == "PUT" and len(rest) == 3 and rest[1] == "lanes":
            return self.put_lane(principal, rest[0], rest[2], body)
        if method == "POST" and len(rest) == 4 and rest[1] == "lanes" and rest[3] == "close":
            return self.close_lane(principal, rest[0], rest[2], body)
        if method == "GET" and len(rest) == 5 and rest[1] == "lanes" and rest[3] == "requests":
            return self.get_request(principal, rest[0], rest[2], rest[4])
        if method == "GET" and len(rest) == 2 and rest[1] == "prompts":
            return self.get_prompts(principal, rest[0])
        if method == "GET" and len(rest) == 2 and rest[1] == "effects":
            return self.get_effects(principal, rest[0])
        if method == "POST" and len(rest) == 3 and rest[1] == "effects":
            return self.post_request(principal, rest[0], {
                **{k: body[k] for k in ("lane", "seq", "generation", "key", "conversation", "disposition", "evidence",
                                        "note") if k in body}, "op": "resolve", "call_id": rest[2]})
        if method == "POST" and len(rest) == 3 and rest[1] == "prompts":
            return self.post_request(principal, rest[0], {**{k: body.get(k) for k in ("lane", "seq", "generation", "key")
                                                             if k in body},
                                                          "op": "respond", "prompt": unquote(rest[2]),
                                                          "answer": body.get("answer")})
        return 404, {"error": "not_found"}

    def server(self, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            # a client that stalls (a body never sent, a connection left open) gives its request
            # slot back after this many seconds (F.3 audit): never held forever
            timeout = float(gateway.cfg.get("request_timeout_s", 30))

            def _reply(self, status: int, out: dict, **headers: str) -> None:
                raw = decimals.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _do(self, method: str) -> None:
                if not gateway.slots.acquire(blocking=False):  # finding #10: at most so many at once
                    self.close_connection = True
                    return self._reply(503, {"error": "busy"}, **{"Retry-After": "1"})
                try:
                    self._serve(method)
                finally:
                    gateway.slots.release()

            def _serve(self, method: str) -> None:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = -1
                if n < 0 or n > gateway.max_body:  # never read: the connection is closed
                    self.close_connection = True
                    return self._reply(413, {"error": "too_large", "max_body_bytes": gateway.max_body})
                try:
                    body = decimals.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    body = None
                auth = self.headers.get("Authorization", "")
                bearer = auth[7:] if auth.startswith("Bearer ") else None
                m = re.fullmatch(r"/v1/sessions/([a-z0-9]+)/stream(?:\?(.*))?", self.path)
                if method == "GET" and m:
                    return self._stream(bearer, m.group(1), parse_qs(m.group(2) or ""))
                if not decimals.is_object(body):
                    status, out = 400, {"error": "bad_body"}
                else:
                    try:
                        status, out = gateway.route(method, self.path, bearer, body)
                    except httpx.HTTPError as e:
                        status, out = 502, {"error": str(e)}
                    except OtherFormat as e:
                        log.error("refused: %s", e)
                        status, out = 503, {"error": "state_format", **e.why}
                raw = decimals.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _stream(self, bearer: str | None, sid: str, q: dict) -> None:
                """Server-sent events: the session's deltas from ``from``, held up to ``wait`` s."""
                principal = gateway.principal(bearer)
                try:
                    start, wait = int(q.get("from", ["0"])[0]), min(float(q.get("wait", ["0"])[0]), 30.0)
                except ValueError:
                    start, wait = -1, 0.0
                try:
                    events = gateway.stream_events(principal, sid, start, wait) if principal and start >= 0 else None
                except OtherFormat as e:
                    return self._reply(503, {"error": "state_format", **e.why})
                if events is None:
                    return self._reply(404, {"error": "not_found"})
                raw = "".join(f"id: {e['id']}\ndata: {decimals.dumps(e)}\n\n" for e in events).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                self._do("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._do("POST")

            def do_PUT(self) -> None:  # noqa: N802
                self._do("PUT")

            def log_message(self, *args: Any) -> None:
                pass

        return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> None:
    """``python -m entelia_session.gateway <config.json> [host:port]``: the gateway as a process (the
    reference deployment); it grants itself the ``sessions`` alias and serves until stopped."""
    import argparse
    a = argparse.ArgumentParser(prog="entelia-gateway", description=main.__doc__)
    a.add_argument("config", type=Path)
    a.add_argument("listen", nargs="?", default="127.0.0.1:8090")
    args = a.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    gw = Gateway(json.loads(args.config.read_text()))
    gw.alias_token("sessions")
    host, _, port = args.listen.rpartition(":")
    http = gw.server(host or "127.0.0.1", int(port))
    log.info("gateway on http://%s:%s", *http.server_address[:2])
    http.serve_forever()


if __name__ == "__main__":
    main()
