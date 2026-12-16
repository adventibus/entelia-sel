"""The shared protocol of the standard programs (docs/spec/programs.md §3).

Every message is one deterministic-CBOR map with a text field ``"p"``. Requests travel in the
envelope ``call(κ, q)``; the answer ``reply(κ, q, out)`` carries the request it answers, so Core's
``ans`` (C3.4) is a function of the reply alone and SEL3's keyed association holds per key.
``out`` is ``{"ok": r}``, ``{"refused": why}`` or ``{"uncertain": None}``: only ``ok`` is grounded.
"""

from __future__ import annotations

from typing import Any

from entelia import Message
from entelia.wire import Endpoint

Ref = dict  # an endpoint reference: Endpoint.to_json(), actual names under canonical names


def ref(ep: Endpoint) -> Ref:
    return ep.to_json()


def ep(r: Any) -> Endpoint | None:
    """The endpoint a reference (or an endpoint) names, or ``None`` for anything else."""
    if isinstance(r, Endpoint):
        return r
    try:
        return Endpoint.from_json(r)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


# ---- the messages: maps with a text field "p" ---------------------------------------------------


class StdMessage(Message, tag_key="p"):
    """A message of the standard protocol: its fields and ``"p"``, its kind."""


class Call(StdMessage, tag="call"):  # SEL3 call(κ, q)
    key: int | str
    req: dict


class Reply(StdMessage, tag="reply"):  # SEL3, C3.4: the answer, echoing its request
    key: int | str
    req: dict
    out: dict


class Env(StdMessage, tag="env"):  # C6.1 E3 delivery
    ep: Any = None


class Member(StdMessage, tag="member"):  # SEL5.4
    pass


class Leave(StdMessage, tag="leave"):
    pass


class Stop(StdMessage, tag="stop"):  # C3.5 X2: the writer asks the reader to end itself
    pass


class Release(StdMessage, tag="release"):  # SEL3/SEL4 T0′: the caller will never send a key below ``below`` here
    below: int


def is_release(m: Release) -> bool:
    return isinstance(m.below, int) and not isinstance(m.below, bool) and m.below >= 0


def give(e: Ref, role: str, **extra: Any) -> dict:
    """Names an endpoint transferred in the same commit, with the role it is given for (C3.3);
    ``"as"`` is not a field name a message class can have, so this one is a plain map."""
    return {"p": "give", "ep": e, "as": role, **extra}


class Offer(StdMessage, tag="offer"):  # SEL5.5 member migration
    mu: Any = None
    ep: Any = None


class Consent(StdMessage, tag="consent"):
    mu: Any = None
    ep: Any = None


class Moved(StdMessage, tag="moved"):
    mu: Any = None
    ep: Any = None


class Prompt(StdMessage, tag="prompt"):  # SEL10: a question on its channel ι
    question: str
    responders: Any = None  # SEL-03 R7: the asker's restriction (the users it accepts an answer from); None: none


class Respond(StdMessage, tag="respond"):  # SEL10: the answer through ι
    answer: Any = None
    principal: Any = None


class Withdraw(StdMessage, tag="withdraw"):  # SEL-03 R4: the asker no longer waits for its call κ (no reply)
    key: Any = None


class Resolved(StdMessage, tag="resolved"):  # SEL10, SEL-03 R2: the service's resolution of ι, written on ι once
    answer: Any = None
    by: Any = None


# ---- calls and answers (SEL3, C3.4) ---------------------------------------------------------------


def is_key(k: Any) -> bool:
    return (isinstance(k, int) and not isinstance(k, bool)) or (isinstance(k, str) and 0 < len(k) <= 128)


def is_call(m: Call) -> bool:
    return is_key(m.key) and isinstance(m.req.get("op"), str)


def is_reply(m: Reply) -> bool:
    return is_key(m.key) and len(m.out) == 1 and next(iter(m.out)) in ("ok", "refused", "uncertain")


def ok(result: Any = None) -> dict:
    return {"ok": {} if result is None else result}


def refused(why: str) -> dict:
    return {"refused": why}


UNCERTAIN = {"uncertain": None}


def outcome(out: dict) -> str:
    return next(iter(out))


def ok_end(out: dict) -> Any:
    """The endpoint reference an ``ok`` answer names under ``"ep"``, if any."""
    result = out.get("ok")
    return result.get("ep") if isinstance(result, dict) else None


# ---- RegistryRef (C6.0) ------------------------------------------------------------------------

SELF = {"self": True}


def endpoint_env(e: Ref) -> dict:
    return {"endpoint": e}


def pending_env(h: Ref) -> dict:
    return {"pending": h}


def env_kind(e: Any) -> str:
    if e is None:
        return "none"
    if e == SELF:
        return "self"
    if isinstance(e, dict) and len(e) == 1 and next(iter(e)) in ("endpoint", "pending") and ep(next(iter(e.values()))):
        return next(iter(e))
    return "invalid"


def env_ref(e: Any) -> Ref | None:
    return e.get("endpoint") if env_kind(e) == "endpoint" else None


def state_of(data_json: list[dict]) -> tuple[str, Any] | None:
    """``(type, state)`` of executor data as the External API returns it (``[{msg, count}]``), the
    state complete: fields encoded only when they differ from their defaults (``omit_defaults``,
    production.md A4) are filled in with their defaults when the type's code is known here."""
    from entelia import codec, packages
    from entelia.wire import Payload

    got = codec.decode_typed(Payload.from_json(data_json))
    if got is None or not isinstance(got[1], dict):
        return got
    type_, value = got
    try:
        cls = packages.program(type_)
    except Exception:  # noqa: BLE001 — a type whose code is not installed here: as it is
        return got
    state = getattr(cls, "State", None)
    omitted = state._omitted() if state is not None and hasattr(state, "_omitted") else {}
    if not omitted:
        return got
    codecs = state._field_codecs()
    return type_, {**{n: codecs[n].encode(d) for n, d in omitted.items()}, **value}
