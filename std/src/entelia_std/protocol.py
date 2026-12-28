"""The shared protocol of the standard programs (docs/spec/programs.md §3).

Every message is one deterministic-CBOR map with a text field ``"p"``. Requests travel in the
envelope ``call(κ, q)``; the answer ``reply(κ, q, out)`` carries the request it answers, so Core's
``ans`` (C3.4) is a function of the reply alone and SEL3's keyed association holds per key.
``out`` is ``{"ok": r}``, ``{"refused": why}`` or ``{"uncertain": None | {"call_id"}}``: only ``ok`` is
grounded.
"""

from __future__ import annotations

from typing import Any, ClassVar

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


class Woke(StdMessage, tag="woke"):  # timing.md Part I: a ``std.wait`` tells the executor that made it its time has come
    id: Any = None


class Earlier(StdMessage, tag="earlier"):  # timing.md Part I: the parent moves its ``std.wait`` to an earlier time
    until_ms: Any = None


def is_earlier(m: Earlier) -> bool:
    """``until_ms``: ms since the epoch, an integer ≥ 0 (timing.md Part I)."""
    return type(m.until_ms) is int and m.until_ms >= 0


def is_woke(m: Woke) -> bool:
    """``id``: an integer or a text of at most 128 characters (timing.md Part I)."""
    return type(m.id) is int or isinstance(m.id, str) and len(m.id) <= 128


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
    responders: Any = None  # mayRespond: the users the asker accepts an answer from; None: anybody
    observers: Any = None  # mayObserve: the users who may see the question and its resolution; None: as responders
    kind: str = "question"  # what is asked (``is_about``): set by the code that asks, never by a model
    about: Any = None  # the fields of that kind, to show as they are; the question says the same in words
    conversation: Any = None  # the conversation the asker works for
    choices: Any = None  # the answers the asker accepts (interaction.md §4.1); written only when given, so a reader
    # that knows no ``choices`` still reads every question that names none (the kind's default applies)
    select: Any = None  # ``"one"`` or ``"many"`` of ``choices``, as the asker set it; written only when set
    expires_at: Any = None  # when the question expires unanswered (ms since the epoch); written only when set
    omit_defaults: ClassVar[tuple[str, ...]] = ("choices", "select", "expires_at")


class Show(StdMessage, tag="show"):  # interaction.md §4.3 ``notify``: a one-way notice on the asker's parent end
    text: str
    observers: Any = None
    conversation: Any = None


def is_about(kind: Any, about: Any) -> bool:
    """``about`` has the fields of ``kind``: ``question`` none; ``approve`` ``{tool, input, cut?}``;
    ``plan`` ``{plan: [{tool, reason}]}``; ``authorize`` ``{service, url}``, a web address."""
    if kind == "question":
        return about is None
    if not isinstance(about, dict):
        return False
    text = lambda d, *fs: all(isinstance(d.get(f), str) for f in fs)  # noqa: E731
    if kind == "approve":
        return text(about, "tool") and set(about) in ({"tool", "input"}, {"tool", "input", "cut"})
    if kind == "plan":
        return set(about) == {"plan"} and isinstance(about["plan"], list) and bool(about["plan"]) \
            and all(isinstance(x, dict) and set(x) == {"tool", "reason"} and text(x, "tool", "reason") for x in about["plan"])
    return kind == "authorize" and set(about) == {"service", "url"} and text(about, "service", "url") \
        and about["url"].startswith(("https://", "http://"))


class Respond(StdMessage, tag="respond"):  # SEL10 ``response μ = (ι, u, r)``: the answer, through ι
    iota: Any = None  # the channel name of ι, refused if it is not the channel the message came on
    request: Any = None  # the request it is the dispatch of, in its sender's ingress record
    answer: Any = None
    principal: Any = None


class Withdraw(StdMessage, tag="withdraw"):  # SEL-03 R4: the asker no longer waits for its call κ (no reply)
    key: Any = None


class Resolved(StdMessage, tag="resolved"):  # SEL10, SEL7.3 ``reply μ = (κ, r)``: ι's resolution, told on ι
    iota: Any = None
    request: Any = None  # κ: the ``Respond`` it answers
    answer: Any = None
    by: Any = None


class Expired(StdMessage, tag="expired"):  # interaction.md §4.6: nobody answered ι's question in time; ι comes back next
    iota: Any = None


class NotAdmitted(StdMessage, tag="not_admitted"):  # SEL10: a response refused: nothing changed, nothing revealed
    iota: Any = None
    request: Any = None  # κ: the ``Respond`` it answers
    why: str = "not_responder"


def names_channel(via: Endpoint, m: Any) -> bool:
    """The message names ι, and came on it."""
    return m.iota == ref(via)["chan"]


def names_end(via: Endpoint, m: Any) -> bool:
    """The message names one end of ι by an endpoint reference ``{chan, sign}`` instead of ι's channel name, and came
    on it (interaction.md §4.4: refused ``bad_request``, never counted as stray)."""
    chan = ref(via)["chan"]
    return m.iota in ({"chan": chan, "sign": "+"}, {"chan": chan, "sign": "-"})


def is_users(x: Any) -> bool:
    """A restriction of a question: None (nobody is excluded) or a list of users."""
    return x is None or isinstance(x, list) and all(isinstance(u, str) for u in x)


def may_respond(question: dict, u: Any) -> bool:
    """``mayRespond(q, u)``, from the question's own data."""
    only = question.get("responders")
    return isinstance(u, str) and (only is None or u in only)


def may_observe(question: dict, u: Any) -> bool:
    """``mayObserve(q, u)``: the question's ``observers``, by default its responders."""
    only = question.get("observers")
    return may_respond(question, u) if only is None else isinstance(u, str) and u in only


# ---- calls and answers (SEL3, C3.4) ---------------------------------------------------------------


def is_key(k: Any) -> bool:
    return (isinstance(k, int) and not isinstance(k, bool)) or (isinstance(k, str) and 0 < len(k) <= 128)


def is_call(m: Call) -> bool:
    return is_key(m.key) and isinstance(m.req.get("op"), str)


def is_reply(m: Reply) -> bool:
    return is_key(m.key) and is_answer(m.out)


def is_answer(out: Any) -> bool:
    return isinstance(out, dict) and len(out) == 1 and next(iter(out)) in ("ok", "refused", "uncertain")


def ok(result: Any = None) -> dict:
    return {"ok": {} if result is None else result}


def why(name: str, /, **detail: Any) -> str | dict:
    """A refusal's reason (README §1): the name alone when it has no detail, else ``{"why": name, ...detail}``."""
    assert detail.keys().isdisjoint({"why"}), "a detail field is never named why"
    return {"why": name, **detail} if detail else name


def refused(reason: str | dict, /, **detail: Any) -> dict:
    """``refused``: ``reason`` a name (with ``detail``), or a reason already made by ``why``."""
    return {"refused": why(reason, **detail) if isinstance(reason, str) else reason}


def reason(out: dict) -> str:
    """The reason's name of a ``refused`` answer (README §1); ``""`` for anything else."""
    r = out.get("refused") if isinstance(out, dict) else None
    return r if isinstance(r, str) else r["why"] if isinstance(r, dict) and isinstance(r.get("why"), str) else ""


UNCERTAIN = {"uncertain": None}


def uncertain(call_id: str | None) -> dict:
    """``uncertain``, naming the external call whose effect is not known (external-effects.md X1, X4)."""
    return {"uncertain": {"call_id": call_id}} if call_id else UNCERTAIN


EFFECT_OPS = ("check_effect", "record_resolution")  # what the holder of an uncertain call asks its Tool (X4)


def uncertain_call(out: dict) -> str | None:
    """The ``call_id`` an ``uncertain`` answer names."""
    v = out.get("uncertain")
    return v["call_id"] if isinstance(v, dict) and isinstance(v.get("call_id"), str) else None


def outcome(out: dict) -> str:
    return next(iter(out))


def ok_end(out: dict) -> Any:
    """The endpoint reference an ``ok`` answer names under ``"ep"``, if any."""
    result = out.get("ok")
    return result.get("ep") if isinstance(result, dict) else None


# ---- RegistryRef (C6.0) ------------------------------------------------------------------------

SELF = {"self": True}
ENV_SCHEMA = {"anyOf": [{"type": "null"}, {"enum": [SELF]},
                        {"type": "object", "properties": {"endpoint": {"type": "endpoint"}},
                         "required": ["endpoint"], "additionalProperties": False},
                        {"type": "object", "properties": {"pending": {"type": "endpoint"}},
                         "required": ["pending"], "additionalProperties": False}]}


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
    production.md A4) are filled in with their defaults when the type's code is known here and reads its format."""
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
    state = getattr(cls, "State", None)  # any program class: it may have no State
    if state is None or not hasattr(state, "_omitted"):
        return got
    omitted = state._omitted()
    codecs = state._field_codecs() if omitted else {}
    if not omitted or "format" in codecs and value.get("format") != state().format:
        return got  # nothing left out; or of another format, whose defaults this code does not know
    return type_, {**{n: codecs[n].encode(d) for n, d in omitted.items()}, **value}
