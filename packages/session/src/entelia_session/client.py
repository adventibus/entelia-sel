"""A client of the User API (docs/spec/user-api.md §3; proposals/request-identity.md §4, revision 5).

One user's numbered requests in one session. The client reserves a work lane and a control lane
on first use, and again when one is full or gone. It numbers its requests in them, sends the
generation it read with every mutating call, and remembers each request by a label of its own
(sent as the request's ``key``, which nothing compares). It never sends a request again on its own:
after a generation change an ``unknown`` or ``retired`` is an unknown outcome, for the caller to
decide.

The transport is a function ``call(method, path, body) -> (status, answer)`` for paths under
``/v1/sessions/{id}``, so the same client serves tests, the reference scenarios and applications.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from typing import Any, Callable

CONTROL = ("respond", "stop", "close", "end", "resolve", "steer", "inspect")  # the requests a control lane takes (R9; lanes.CONTROL)

Call = Callable[[str, str, "dict | None"], "tuple[int, dict]"]


class Refused(Exception):
    """The gateway refused to give a lane: ``(status, answer)``, e.g. 404 for a session the user
    cannot see, 403 without ``session:reserve``, 429 at the lane limit."""

    def __init__(self, status: int, answer: dict) -> None:
        super().__init__(status, answer)
        self.status, self.answer = status, answer


class SessionClient:
    def __init__(self, call: Call, poll_s: float = 0.2, lane_timeout_s: float = 60.0) -> None:
        self.call, self.poll_s, self.lane_timeout_s = call, poll_s, lane_timeout_s
        self.lanes: dict[str, list] = {}  # kind → [lane id, next seq, to]
        self.sent: dict[str, tuple[str, int]] = {}  # label → (lane, seq)
        self.conversations: dict[str, str] = {}  # label → the conversation id U gave

    # ---- lanes (R2, R4, R10) -------------------------------------------------------------------

    def view(self) -> tuple[int, dict]:
        """``GET …/lanes``: ``next_seq``, the caller's lanes, the generation and journal length."""
        return self.call("GET", "/lanes", None)

    def generation(self) -> int | None:
        return self.view()[1].get("generation")

    def lane(self, kind: str, own: str | None = None) -> list:
        """The open lane of ``kind``, reserved when there is none or it is full. One reserve is
        repeated with the same id and ``at`` until it is granted; a ``409`` (another reserve took
        the number, or a restore) starts again with a new id at the new ``next_seq``."""
        name = own or kind
        held = self.lanes.get(name)
        if held is not None and held[1] < held[2]:
            return held
        deadline = time.monotonic() + self.lane_timeout_s
        asked: dict[str, Any] = {}  # the reserve repeated: its lane id and body
        while True:
            if not asked:
                status, view = self.view()
                if status != 200:
                    raise Refused(status, view)
                asked = {"lane": secrets.token_hex(16),
                         "body": {"at": view["next_seq"], "generation": view["generation"], "kind": kind}}
            status, out = self.call("PUT", f"/lanes/{asked['lane']}", asked["body"])
            if status == 200:
                self.lanes[name] = [out["lane"], out["next"], out["to"]]
                return self.lanes[name]
            if status == 409:
                asked = {}
            elif (status, out) == (429, {"error": "too_many_inputs"}):
                pass                        # its earlier reserves are not taken yet (session.md C1): asked again later
            elif status != 202:
                raise Refused(status, out)
            if time.monotonic() > deadline:
                raise TimeoutError(f"no {kind} lane granted")
            time.sleep(self.poll_s)

    def close_lane(self, kind: str) -> tuple[int, dict]:
        """``lane_close`` on the client's lane of ``kind`` (a lost client's lane is closed by the
        user's choice, not by this client): no request is taken in it any more."""
        held = self.lanes.pop(kind, None)
        if held is None:
            return 200, {}
        return self.call("POST", f"/lanes/{held[0]}/close", {"generation": self.generation()})

    # ---- requests (R3) -----------------------------------------------------------------------------

    def post(self, label: str, body: dict, own: str | None = None) -> tuple[int, dict]:
        """A new request labelled ``label``: ``(status, answer)`` of the gateway. If its lane is gone
        (``409 lane``, e.g. removed by a restore), it goes into a new lane: a new request, never a
        resend of one whose outcome is unknown. ``own``: the name of a work lane apart from the others."""
        try:
            status, out = self._send(label, body, own)
            if (status, out) == (409, {"error": "lane"}):
                self.lanes.pop(own or self.kind(body), None)
                status, out = self._send(label, body, own)
        except Refused as e:
            return e.status, e.answer
        return status, out

    @staticmethod
    def kind(body: dict) -> str:
        return "control" if body.get("op", "task") in CONTROL else "work"

    def _send(self, label: str, body: dict, own: str | None = None) -> tuple[int, dict]:
        lane = self.lane(self.kind(body), own)
        seq = lane[1]
        lane[1] += 1
        self.sent[label] = (lane[0], seq)
        conv = body.get("conversation")
        return self.raw({**body, "op": body.get("op", "task"), "key": label, "lane": lane[0], "seq": seq,
                         **({"conversation": self.conversations.get(conv, conv)} if conv is not None else {})})

    def raw(self, value: dict) -> tuple[int, dict]:
        """A request exactly as given (its own lane and seq: a retry, or a test of a refusal), with
        the generation read now."""
        value = {**value, "generation": self.generation()}
        if value.get("op") == "respond":
            prompt = value.pop("prompt")
            return self.call("POST", f"/prompts/{prompt}", value)
        return self.call("POST", "/requests", value)

    def respond(self, label: str, prompt: str, answer: Any) -> tuple[int, dict]:
        """``respond`` to a prompt: a control request."""
        return self.post(label, {"op": "respond", "prompt": prompt, "answer": answer})

    def effects(self) -> dict:
        """``GET …/effects``: the session's unresolved uncertain effects, and those a restore abandoned."""
        return self.call("GET", "/effects", None)[1]

    def resolve(self, label: str, call_id: str, disposition: str, evidence: str | None = None,
                note: str | None = None) -> tuple[int, dict]:
        """``resolve`` an uncertain effect: a control request, decided once (external-effects.md X4)."""
        return self.post(label, {"op": "resolve", "call_id": call_id, "disposition": disposition,
                                 **({"evidence": evidence} if evidence is not None else {}),
                                 **({"note": note} if note is not None else {})})

    def status(self, label: str) -> dict:
        """The request's status; ``unknown`` (with the generation and journal length read now) for
        a label never sent."""
        if label not in self.sent:
            view = self.view()[1]
            return {"status": "unknown", **{k: view[k] for k in ("generation", "journal_length") if k in view}}
        lane, seq = self.sent[label]
        out = self.call("GET", f"/lanes/{lane}/requests/{seq}", None)[1]
        result = out.get("result")
        conv = out.get("conversation") or (isinstance(result, dict) and isinstance(result.get("ok"), dict)
                                           and result["ok"].get("conversation"))
        if conv:
            self.conversations[label] = conv
        return out

    def conversation(self, label: str) -> str:
        """The id of the conversation the request labelled ``label`` opened (or ran in)."""
        if label not in self.conversations:
            self.status(label)
        return self.conversations[label]

    def placed(self, label: str) -> tuple[str, int]:
        return self.sent[label]

    def low(self, label: str) -> int | None:
        """``low`` of the lane holding the request labelled ``label`` (None: no such lane now)."""
        lane = self.sent[label][0]
        return next((ln["low"] for ln in self.view()[1].get("lanes", []) if ln["lane"] == lane), None)

    # ---- files of any size (docs/spec/user-api.md, Files) -----------------------------------------------

    def file(self, action: str, path: str, timeout_s: float = 60.0, **fields: Any) -> dict:
        """One ``file`` request and its result, released once read. ``Refused`` if it is not taken, or if a
        restore left its outcome unknown (``unknown`` before that: the session has not read it yet). These requests
        have a lane of their own: to release one is to release all before it, and another's result may be unread."""
        label = f"file-{secrets.token_hex(8)}"
        deadline, generation = time.monotonic() + timeout_s, self.generation()
        while (sent := self.post(label, {"op": "file", "action": action, "path": path, **fields}, own="files"))[0] == 429:
            if time.monotonic() > deadline:  # no room until something of the session is released
                raise Refused(*sent)
            time.sleep(self.poll_s)
        if sent[0] != 202:
            raise Refused(*sent)
        while (out := self.status(label))["status"] != "done":
            if out["status"] in ("refused", "retired") or out["status"] == "unknown" and out.get("generation") != generation:
                raise Refused(409, out)
            if time.monotonic() > deadline:
                raise TimeoutError(f"file {action} {path}")
            time.sleep(self.poll_s)
        self.release(label)
        del self.sent[label]
        return out["result"]

    UNSURE_TRIES = 8                        # how often ``upload`` goes on after an ``uncertain`` part or end

    def upload(self, path: str, data: bytes, upload: str | None = None, exclusive: bool = False, part: int | None = None) -> dict:
        """Writes ``data`` in parts; the file appears whole, at the end. Given the same ``upload`` id and
        data again (after a failure, also by another client), it continues where the storage stands.
        ``part``: the bytes in one part, if fewer than the largest allowed."""
        said: dict[str, Any] = {"upload": upload or secrets.token_hex(16), "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        at = self.file("write_status", path, **said)
        size = min(part or len(data), at["ok"]["part_bytes"]) if "ok" in at else 0
        # A part or the end whose Worker was lost may be ``uncertain``. Each is repeat-safe (a part is immutable, the end
        # answers from what is staged), so the client asks again, by a new request, where the storage stands.
        for _ in range(self.UNSURE_TRIES):
            while "ok" in at and at["ok"]["next"] < len(data):
                n = at["ok"]["next"]
                at = self.file("write_part", path, **said, offset=n, data=base64.b64encode(data[n:n + size]).decode())
            if "uncertain" in at:
                at = self.file("write_status", path, **said)
                continue
            if "ok" not in at:
                return at
            at = self.file("write_end", path, **said, exclusive=exclusive)
            if "uncertain" not in at:
                return at
            at = self.file("write_status", path, **said)
        return at

    def download(self, path: str) -> bytes | None:
        """A file, read in ranges that are all of one version of it (begun again when it changes); None
        if there is none."""
        while True:
            got, version = b"", None
            while True:
                out = self.file("read", path, encoding="base64", offset=len(got))
                if "ok" not in out:
                    return None
                version = version or out["ok"]["version"]
                if out["ok"]["version"] != version:
                    break
                got += base64.b64decode(out["ok"]["data"])
                if len(got) >= out["ok"]["size"]:
                    return got

    # ---- release (R4) ------------------------------------------------------------------------------

    def release(self, label: str | None = None) -> tuple[int, dict]:
        """Releases the client's lanes up to and including ``label``'s request (only its lane), or
        through each lane's last request. Call it once the results are read."""
        if label is not None:
            targets = [(self.sent[label][0], self.sent[label][1] + 1)]
        else:
            targets = [(lane, nxt) for lane, nxt, _ in self.lanes.values()]
        answers = []
        for lane, below in targets:
            answers.append(self.call("POST", "/requests", {"op": "release", "lane": lane, "below": below,
                                                           "generation": self.generation()}))
        bad = [a for a in answers if a[0] not in (200, 202)]
        return bad[0] if bad else (answers[0] if answers else (200, {}))
