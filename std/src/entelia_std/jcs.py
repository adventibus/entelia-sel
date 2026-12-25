"""Canonical JSON (RFC 8785, JCS): one text for one value, so that a digest of it names the value."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any


def _number(x: float) -> str:
    """A float as ECMAScript writes it (RFC 8785 §3.2.2.3)."""
    if not math.isfinite(x):
        raise ValueError("JCS: not a JSON number")
    if x == 0:
        return "0"
    sign, x = ("-", -x) if x < 0 else ("", x)
    mantissa, _, exponent = f"{x!r}".partition("e")
    whole, _, fraction = mantissa.partition(".")
    fraction = "" if fraction == "0" else fraction
    point = len(whole) + int(exponent or 0)  # the decimal point's place in the digits
    digits = (whole + fraction).lstrip("0")
    point -= len(whole + fraction) - len(digits)
    digits = digits.rstrip("0")
    n = len(digits)
    if n <= point <= 21:
        return sign + digits + "0" * (point - n)
    if 0 < point <= 21:
        return f"{sign}{digits[:point]}.{digits[point:]}"
    if -6 < point <= 0:
        return f"{sign}0.{'0' * -point}{digits}"
    e = point - 1
    return f"{sign}{digits[0]}{'.' + digits[1:] if n > 1 else ''}e{'+' if e > 0 else '-'}{abs(e)}"


def jcs(value: Any) -> str:
    if value is None or isinstance(value, (bool, str)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)  # exact, also beyond 2^53 (where RFC 8785 leaves the range of JSON numbers)
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(jcs(v) for v in value) + "]"
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise TypeError("JCS: a key that is no text")
        keys = sorted(value, key=lambda k: k.encode("utf-16-be", "surrogatepass"))
        return "{" + ",".join(f"{jcs(k)}:{jcs(value[k])}" for k in keys) + "}"
    raise TypeError(f"JCS: not a JSON value: {type(value).__name__}")


def sha256(value: Any) -> str:
    """The digest of ``value``'s canonical form."""
    return hashlib.sha256(jcs(value).encode("utf-8", "surrogatepass")).hexdigest()
