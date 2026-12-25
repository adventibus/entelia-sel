"""The check "each non-repeatable call invoked at most once" (``invocations.py``) tells the same call invoked twice,
which breaks recovery, from two calls for the same command, which do not."""

from __future__ import annotations

import pytest
from invocations import once, same_command

END = {"chan": {"alloc": [122, 0, 3]}, "sign": "-"}


def run(key: int, call_id: str, argv: list[str]) -> dict:
    return {"argv": argv, "tag": [END, key], "call_id": call_id, "runtime": "sbx-1", "right": 1}


def row(key: int, call_id: str, attempts: int = 1, class_: str = "nonrepeatable") -> dict:
    return {"call_id": call_id, "class": class_, "identity": {"end": END, "key": key, "op": "run"},
            "attempts": [{"n": n} for n in range(1, attempts + 1)]}


ECHO = ["echo", "survived-9"]


def test_a_reservation_not_invoked_is_no_invocation():
    # attempts 0 or 1 and no invocation: nothing broken (the outcome of one attempt may be unknown)
    assert once([], [row(9, "a", attempts=0), row(10, "b")]) == []


def test_two_calls_for_the_same_command_are_each_invoked_once():
    runs = [run(9, "a", ECHO), run(13, "b", ECHO)]
    assert once(runs, [row(9, "a"), row(13, "b")]) == []
    assert same_command(runs) == 1  # the model asked again: measured, not a failure


@pytest.mark.parametrize("runs, rows, said", [
    # the same call, invoked again under its own call_id
    ([run(9, "a", ECHO), run(9, "a", ECHO)], [row(9, "a")], "invoked 2 times"),
    # the same call, invoked again under a new reservation: still one logical call
    ([run(9, "a", ECHO), run(9, "b", ECHO)], [row(9, "a"), row(9, "b")], "invoked 2 times"),
    # a second attempt of a non-repeatable call
    ([run(9, "a", ECHO)], [row(9, "a", attempts=2)], "2 attempts"),
    # an invocation the ledger never reserved
    ([run(9, "a", ECHO)], [], "without a reservation"),
    # an invocation with a row but no attempt reserved (a row ``unsettled`` makes for a call never started)
    ([run(9, "a", ECHO)], [row(9, "a", attempts=0)], "0 attempts reserved"),
    # an invocation under another call's reservation
    ([run(9, "a", ECHO)], [row(10, "a")], "invoked as"),
    # a run reserved as repeatable
    ([run(9, "a", ECHO)], [row(9, "a", class_="idempotent")], "as a idempotent call"),
])
def test_the_same_call_invoked_twice_is_told(runs, rows, said):
    wrong = once(runs, rows)
    assert wrong and any(said in w for w in wrong), wrong
