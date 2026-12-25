"""A process that makes one external call through the effect ledger, as a Tool's Worker does, and may
be killed at a given point. The external service is a file: each execution appends one line.

``python -m fixtures.effect_process '<json>'``: ``{ledger, ns, service, key, class, crash?, hold?,
broken?, go?}``. ``crash``: ``reserved`` (after the reservation, before the call), ``called`` (after
the service did it, before its end is recorded). ``hold``: a file; the call stays in the service
while it exists. ``broken``: the ledger lets every class repeat (what the tests guard against)."""

import json
import os
import signal
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from entelia_std import effects, runtime
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.record import Kept

END = {"chan": {"init": 1}, "sign": "+"}


def tool(**declared):
    return SimpleNamespace(**{"target": lambda s, job: {"service": "counter"}, "identified": lambda req: req,
                              "shown": lambda req: req, **declared})


def state(ledger_id="", ledger_seq=0):
    return SimpleNamespace(ledger_id=ledger_id, ledger_seq=ledger_seq)


def job(key, **req) -> Job:
    return Job(P.ep(END), key, {"op": "add", **req})


def entry(key, **kept) -> dict:
    """An entry of a Tool's record, as a snapshot has it."""
    return Kept(job(key), **kept).to_value()


def call(key, class_="nonrepeatable", s=None, commit=(7, 1), **declared):
    return effects.Call(tool(**declared), s or state(), job(key), class_, list(commit))


def main(a: dict) -> None:
    runtime.configure({"effect_ledger": a["ledger"], "system_namespace": a["ns"]})
    if a.get("broken"):
        effects.repeatable = lambda row, now: True
    c = call(a["key"], a.get("class", "nonrepeatable"), **a.get("declared", {}))
    while a.get("go") and not Path(a["go"]).exists():
        time.sleep(0.001)

    def invoke():
        if a.get("crash") == "reserved":
            os.kill(os.getpid(), signal.SIGKILL)
        with open(a["service"], "a") as f:
            f.write(f"{effects.current_call_id()}\n")
        if a.get("crash") == "called":
            os.kill(os.getpid(), signal.SIGKILL)
        while a.get("hold") and Path(a["hold"]).exists():
            time.sleep(0.01)
        return {"ok": {"done": a["key"]}}

    try:
        c.reserve()
    except effects.NeverAgain:
        print("never_again")
        return
    print(json.dumps(c.run(invoke, [7, 1])))


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
