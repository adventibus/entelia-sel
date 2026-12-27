"""Streamed output (proposals/package-lifecycle.md §3, approved 2026-12-14): a display aid outside
the model. The committed answer stays the only result.

- A conversation's stream reference is ``stream:<session>:<conversation>``. ``U`` gives it to the
  conversation's Agent, which sends it with each inference request.
- The credential is ``HMAC(stream_key, reference)``, where ``stream_key`` is a secret of the
  deployment's credential store. Only the Model Workers and the gateway read it; it is never in a
  state.
- A Model Worker posts each delta to the gateway (``stream_url``) with that credential. The gateway
  recomputes it and checks the reference against the session's ``U``, keeps the deltas in memory
  only, and relays them to the session's principal as server-sent events marked ``committed:
  false``. A failed post changes nothing.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

import httpx


def credential(key: str, reference: str) -> str:
    return hmac.new(key.encode(), reference.encode(), hashlib.sha256).hexdigest()


def reference(session: str, conversation: str) -> str:
    return f"stream:{session}:{conversation}"


def _parts(reference: Any) -> tuple[str | None, str | None]:
    """``(session, conversation)``; neither id has a colon."""
    if not isinstance(reference, str) or not reference.startswith("stream:"):
        return None, None
    session, _, conversation = reference[len("stream:"):].partition(":")
    return session or None, conversation or None


def session_of(reference: Any) -> str | None:
    return _parts(reference)[0]


def conversation_of(reference: Any) -> str | None:
    return _parts(reference)[1]


class Poster:
    """A Model Worker's deltas for one inference attempt, posted in order; failures dropped (best effort). Each event
    carries the attempt's mark (``attempt``: when it started, Worker-clock ms), and an attempt that does not become the
    answer ends with ``abandoned: true``, so a display can drop its text (model.md §6)."""

    def __init__(self, url: str, key: str, reference: str, turn: Any, attempt: int | None = None) -> None:
        self.url, self.reference, self.turn, self.attempt = url.rstrip("/") + "/v1/streams", reference, turn, attempt
        self.headers = {"Authorization": f"Bearer {credential(key, reference)}"}
        self.http = httpx.Client(timeout=5)
        self.n = 0

    def post(self, event: dict) -> None:
        try:
            self.http.post(self.url, headers=self.headers,
                           json={"ref": self.reference, "turn": self.turn, "n": self.n,
                                 **({"attempt": self.attempt} if self.attempt is not None else {}), **event})
        except httpx.HTTPError:
            pass
        self.n += 1

    def delta(self, text: str) -> None:
        if text:
            self.post({"delta": text})

    def end(self, abandoned: bool = False) -> None:
        self.post({"end": True, **({"abandoned": True} if abandoned else {})})
        self.http.close()
