"""Saying what happened to an effect of unknown outcome (docs/spec/proposals/external-effects.md X4): what whoever
decides it, an Agent or a User executor, does alike. It asks the Tool whether the disposition may be said
(``check_effect``), commits the decision, and has the Tool's ledger record it (``record_resolution``)."""

from __future__ import annotations

from typing import Any

from . import protocol as P
from .jcs import sha256

TEXT_MAX = 1024     # characters of evidence and of a note
# what may follow each disposition: never a repetition, only a new call, with a new key. ``superseded`` (tool.md §6)
# is decided only by the end that made the later call, never asked of a decider here (``well_formed``)
RETRY = {"happened": "none", "not_happened": "new_call_allowed", "superseded": "none"}
ASKED = ("happened", "not_happened")


def well_formed(req: dict) -> bool:
    """``{call_id, disposition, evidence?, note?}``, texts of a bounded length."""
    return isinstance(req.get("call_id"), str) and req.get("disposition") in ASKED \
        and all(v is None or isinstance(v, str) and len(v) <= TEXT_MAX for v in (req["call_id"], req.get("evidence"), req.get("note")))


def looked_up(out: dict) -> dict:
    """The Tool's answer to ``check_effect``: ``{allowed: True, basis, at, result?}``, or ``{allowed: False, why, …}``."""
    if P.outcome(out) == "ok" and isinstance(out["ok"], dict):
        return out["ok"] if out["ok"].get("allowed") else {"allowed": False, **out["ok"], "why": out["ok"].get("why", "unknown_call")}
    return {"allowed": False, "why": str(out.get("refused", "unknown_call"))}


def decide(name: list, req: dict, got: dict) -> dict:
    """The decision. ``name``: what it is the answer to, never the same twice."""
    optional = {k: req[k] for k in ("under", "evidence", "note") if req.get(k) is not None}   # absent, never null (tool.md §4.2)
    return {"resolution_id": sha256(name), "call_id": req["call_id"], "disposition": req["disposition"], "by": req["by"],
            "at": got["at"], **optional, "basis": got["basis"], "retry": RETRY[req["disposition"]]}
