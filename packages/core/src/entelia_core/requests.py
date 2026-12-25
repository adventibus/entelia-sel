"""The shape of a request (README §4, R2, P5): its ``op`` and the fields its operation names, each of its type. A
field missing, of another type, or not named is ``bad_request``. And one page of a list (README §7)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from entelia_std import bounds
from entelia_std import protocol as P

Check = Callable[[Any], bool]


def text(v: Any) -> bool:
    return isinstance(v, str)


def mapping(v: Any) -> bool:
    return isinstance(v, dict)


def flag(v: Any) -> bool:
    return isinstance(v, bool)


def end(v: Any) -> bool:
    return P.ep(v) is not None


def integer(lo: int | None = None, hi: int | None = None) -> Check:
    return lambda v: type(v) is int and (lo is None or v >= lo) and (hi is None or v <= hi)


def texts(most: int | None = None, longest: int | None = None) -> Check:
    return lambda v: isinstance(v, list) and (most is None or len(v) <= most) \
        and all(isinstance(t, str) and (longest is None or len(t) <= longest) for t in v)


def well_formed(req: dict, required: dict[str, Check], optional: dict[str, Check] | None = None) -> bool:
    fields = {"op": text, **required, **(optional or {})}
    return set(req) <= set(fields) and all(k in req for k in required) and all(fields[k](req[k]) for k in req)


PAGE = {"limit": integer(1, 256), "cursor": text}     # README §7


def page(items: list, limit: int, room: int, size: Callable[[Any], int] = bounds.size) -> int:
    """How many of ``items``, from the first, one answer shows: at most ``limit``, together within ``room`` bytes, and
    at least one."""
    n, spent = 0, 0
    for x in items[:limit]:
        spent += size(list(x) if isinstance(x, tuple) else x)
        if n and spent > room:
            break
        n += 1
    return n
