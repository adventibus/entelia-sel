"""Numbers the codec has no value for, carried exactly (docs/spec/programs.md §19).

The codec's data model has integers from −2^64 to 2^64 − 1 and no fractions. Every other JSON number is
carried in SEL's data as an object of one entry, the number's own text::

    0.5  →  {"$number": "0.5"}        1.0  →  {"$number": "1.0"}        1e400  →  {"$number": "1e400"}

Nothing is rounded: the text is written out again as it came. An integer within the codec's range
stays an integer. ``NaN`` and the infinities are no JSON numbers: refused.

**It cannot be forged.** In every object read from outside, a key ``$number`` gets one more ``$``
(``$number`` → ``$$number`` → ``$$$number`` …), whatever else the object holds, and loses it again when
written. So ``{"$number": …}`` in the data is always a number this module made, and an ordinary object
that looks like one arrives unchanged.

**The boundaries.** ``loads`` reads JSON from outside (a model's answer, an MCP server's, a user's
request, an exposed program's input); ``dumps`` writes it (a model's request, a tool's input, what a user
is shown). ``of`` and ``plain`` do the same for Python values, at code that has no JSON text. In
between, data is only moved and compared: by value, with ``normal``.

A text nested more than ``NESTED`` deep is read by none of them: ``ValueError``, as for any other text
that is no JSON. What may be *kept* is nested much less (``bounds.DEPTH``)."""

from __future__ import annotations

import json
import math
import re
from typing import Any

from entelia.codec import INT_MAX, INT_MIN

KEY = "$number"
MAX_CHARS = 256  # of a number's text: a longer one is refused (ValueError)
NESTED = 1000  # containers in each other in a JSON text from outside; a deeper one is refused (ValueError)
NUMBER = re.compile(r"(-?)(0|[1-9][0-9]*)(?:\.([0-9]+))?(?:[eE]([+-]?[0-9]+))?")
LIKE = re.compile(r"\$+number")  # the keys that are escaped
# in the text ``json.dumps`` writes of data; a quote that is part of a string has a ``\`` before it there
CARRIED = re.compile(r'\{\s*"\$number": "(' + re.sub(r"\((?!\?)", "(?:", NUMBER.pattern) + r')"\s*\}')
ESCAPED = re.compile(r'(?<!\\)"\$(\$+number": )')

# An integer or a number carried by its text: for an initialization schema (the SDK's checker sees
# the data, and its ``number`` is an integer there).
SCHEMA = {"anyOf": [{"type": "integer"}, {"type": "object", "required": [KEY], "additionalProperties": False,
                                          "properties": {KEY: {"type": "string", "maxLength": MAX_CHARS}}}]}


def is_number(v: Any) -> bool:
    """``v`` is a number carried by its text."""
    return isinstance(v, dict) and len(v) == 1 and isinstance(v.get(KEY), str) and len(v[KEY]) <= MAX_CHARS \
        and NUMBER.fullmatch(v[KEY]) is not None


def is_object(v: Any) -> bool:
    """``v`` is a JSON object, and not a number carried as one."""
    return isinstance(v, dict) and not is_number(v)


# ---- JSON text ------------------------------------------------------------------------------------

def _number(text: str) -> dict:
    if len(text) > MAX_CHARS:
        raise ValueError(f"a number of {len(text)} characters, at most {MAX_CHARS}")
    return {KEY: text}


def _integer(text: str) -> int | dict:
    if len(text) <= 21 and text != "-0" and INT_MIN <= int(text) <= INT_MAX:
        return int(text)
    return _number(text)


def _refused(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON number")


def _escaped(k: str) -> str:
    return "$" + k if LIKE.fullmatch(k) else k


def deeper(v: Any, n: int) -> bool:
    """``v`` has more than ``n`` containers in each other."""
    level = [v]
    for _ in range(n + 1):
        # each once: a program's own value may hold one many times, or itself
        level = list({id(x): x for x in level if isinstance(x, (dict, list, tuple))}.values())
        if not level:
            return False
        level = [y for x in level for y in (x.values() if isinstance(x, dict) else x)]
    return True


class TooDeep(ValueError):
    def __init__(self) -> None:
        super().__init__(f"nested more than {NESTED} levels")


class _Decoder(json.JSONDecoder):
    """``decode`` and ``raw_decode`` of a text from outside (the first calls the second)."""

    def raw_decode(self, s: str, idx: int = 0) -> tuple[Any, int]:
        try:
            v, end = super().raw_decode(s, idx)
        except RecursionError:
            raise TooDeep from None
        if deeper(v, NESTED):
            raise TooDeep
        return v, end


def _decoder(constant: Any) -> json.JSONDecoder:
    return _Decoder(parse_float=_number, parse_int=_integer, parse_constant=constant,
                    object_pairs_hook=lambda pairs: {_escaped(k): v for k, v in pairs})


decoder, _with_constants = _decoder(_refused), _decoder(float)


def loads(text: str | bytes, constants: bool = False) -> Any:
    """The data of a JSON text from outside. ``ValueError`` if it is none, and for ``NaN`` and the
    infinities. With ``constants`` those are left as Python floats, which no commit can hold
    (``bounds.fit`` refuses them): for an answer whose other parts must still be read."""
    return (_with_constants if constants else decoder).decode(text if isinstance(text, str) else text.decode())


def dumps(v: Any, sort_keys: bool = False, ensure_ascii: bool = True, constants: bool = False,
          indent: int | None = None, default: Any = None) -> str:
    """The JSON text of data: numbers as they came, everything else as ``json.dumps`` writes it (its
    keys sorted as the data has them). ``NaN`` and the infinities are ``ValueError``, unless ``constants``.
    ``indent`` and ``default`` are ``json.dumps``'s."""
    text = json.dumps(v, sort_keys=sort_keys, ensure_ascii=ensure_ascii, allow_nan=constants, indent=indent, default=default)
    if KEY + '"' not in text:  # nothing carried and nothing escaped
        return text
    return ESCAPED.sub(r'"\1', CARRIED.sub(lambda m: m[1] if len(m[1]) <= MAX_CHARS else m[0], text))


# ---- Python values --------------------------------------------------------------------------------

def of(v: Any) -> Any:
    """The data of a Python value (what ``loads(json.dumps(v))`` gives)."""
    return loads(json.dumps(v, allow_nan=False))


def plain(v: Any) -> Any:
    """The Python value of data, for code that computes: a carried number is a ``float`` (or an
    ``int``), so this, and only this, may round."""
    return json.loads(dumps(v))


def admit(v: Any) -> Any:
    """``v`` with the finite floats a program's own code left in its data carried as numbers. Keys are
    not escaped: ``v`` is data already."""
    if isinstance(v, float) and math.isfinite(v):
        return {KEY: repr(v)}
    if isinstance(v, dict):
        return {k: admit(x) for k, x in v.items()}
    return [admit(x) for x in v] if isinstance(v, (list, tuple)) else v


# ---- by value ---------------------------------------------------------------------------------------

def normal(v: Any) -> Any:
    """``v`` with each number in the one form of its value, so that equal numbers are equal data and
    have one digest: an integer of the codec's range as an integer (``1.0``, ``10e-1`` → ``1``), any
    other as its digits and a power of ten (``0.5``, ``5e-1``, ``0.50`` → ``5e-1``)."""
    if is_number(v):
        m = NUMBER.fullmatch(v[KEY])
        assert m is not None                # is_number(v)
        sign, whole, fraction, power = m.groups()
        digits = (whole + (fraction or "")).lstrip("0")
        e = int(power or 0) - len(fraction or "")
        kept = digits.rstrip("0")
        e += len(digits) - len(kept)
        if not kept:
            return 0
        if 0 <= e <= 20 and INT_MIN <= (n := int(f"{sign}{kept}") * 10**e) <= INT_MAX:
            return n
        return {KEY: f"{sign}{kept}e{e}"}
    if isinstance(v, dict):
        return {k: normal(x) for k, x in v.items()}
    return [normal(x) for x in v] if isinstance(v, list) else v
