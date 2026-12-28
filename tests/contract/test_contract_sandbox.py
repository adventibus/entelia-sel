"""Sandbox, Part I (docs/spec/executors/sandbox.md; tool.md for settlement), from outside only.

Roles (contract_impls): ``manage``, the management end of a standalone Sandbox, ``policy.command_s`` 30.
"""

from __future__ import annotations

import re
import time

import pytest

import contract_impls
from contract_forms import call_id, detail, kind, ok, reason, refused, sizes
from contract_harness import until

IMPLS = contract_impls.of("sandbox")
COUNT = ["sh", "-c", "echo . >> count; wc -l < count"]


@pytest.fixture(params=IMPLS, ids=repr)
def box(request, system):
    return system(request.param)


@pytest.fixture(params=IMPLS, ids=repr)
def box_composed(request, contract):
    """On a real Engine and Workers: a Worker lost, a command in flight while the client goes on."""
    return contract(request.param)


def exec_end(box) -> dict:
    got = ok(box.ask(box.end("manage"), {"op": "narrow"}))
    assert set(got) == {"ep"}
    return got["ep"]


def check_run_result(r: dict) -> None:
    assert {"exit", "timed_out", "stdout", "stderr", "changes", "runtime"} <= set(r), sorted(r)
    for s in ("stdout", "stderr"):
        assert set(r[s]) >= {"text", "cut", "bytes"}
    assert r["changes"] is None                                                  # standalone: §4.1
    assert r["runtime"]["found"] in ("created", "reused", "resumed", "recreated")
    assert isinstance(r["runtime"]["generation"], int)


# ---- §4 ok shapes ----------------------------------------------------------------------------------------------


def test_describe_shape(box):
    d = ok(box.ask(box.end("manage"), {"op": "describe"}))
    assert {"mode", "connection", "policy", "capabilities", "worker_limits", "timed", "effects", "ops", "offer"} <= set(d)
    assert d["mode"] == "standalone" and d["effects"]["class"] == "nonrepeatable"
    assert {"idle_ms", "lifetime_ms", "release_retry_ms"} <= set(d["timed"])
    assert "run" in {t.get("operation") for t in d["offer"]["tools"]}
    sizes(d)                                                               # tool.md §4.3 (C8)


def test_run_ok_shapes(box):
    x = exec_end(box)
    r = ok(box.ask(x, {"op": "run", "argv": ["sh", "-c", "echo out; echo err >&2"]}))
    check_run_result(r)
    assert r["exit"] == 0 and r["timed_out"] is False
    assert r["stdout"]["text"] == "out\n" and r["stderr"]["text"] == "err\n" and r["stdout"]["cut"] is False
    assert r["runtime"]["found"] == "created"
    again = ok(box.ask(x, {"op": "run", "argv": ["true"]}))
    assert again["runtime"]["found"] == "reused" and again["runtime"]["generation"] == r["runtime"]["generation"]
    failed = ok(box.ask(x, {"op": "run", "argv": ["sh", "-c", "exit 3"]}))      # README §2 rule 1: ran and failed
    assert failed["exit"] == 3
    slow = ok(box.ask(x, {"op": "run", "argv": ["sleep", "20"], "timeout_s": 1}))
    assert slow["exit"] is None and slow["timed_out"] is True
    st = ok(box.ask(x, {"op": "status"}))
    assert {"mode", "runtime", "commands"} <= set(st) and st["runtime"]["status"] == "ready"


def test_background_run(box):
    x = exec_end(box)
    started = ok(box.ask(x, {"op": "start", "argv": ["sh", "-c", "sleep 1; echo bg"]}))
    assert re.fullmatch(r"run-[0-9a-f]{16}", started["run"]) and "runtime" in started
    run = started["run"]
    done = until(lambda: (p := ok(box.ask(x, {"op": "poll", "run": run})))["status"] != "running" and p, 60, "exited")
    assert done["status"] == "exited" and done["exit"] == 0 and done["stdout"]["text"] == "bg\n"
    assert ok(box.ask(x, {"op": "poll", "run": run})) == done                    # the recorded result, every time
    assert ok(box.ask(box.end("manage"), {"op": "poll", "run": run}))["status"] == "exited"   # management sees all
    other = exec_end(box)
    assert reason(box.ask(other, {"op": "poll", "run": run})) == "unknown_run"   # a run id is a name, not a right
    assert reason(box.ask(other, {"op": "cancel", "run": run})) == "unknown_run"


def test_cancel(box):
    x = exec_end(box)
    run = ok(box.ask(x, {"op": "start", "argv": ["sleep", "30"]}))["run"]
    assert ok(box.ask(x, {"op": "cancel", "run": run})) == {"cancelled": True}
    p = until(lambda: (p := ok(box.ask(x, {"op": "poll", "run": run})))["status"] != "running" and p, 60, "ended")
    assert p["status"] == "cancelled"


# ---- §5 refusals, §3 authority -------------------------------------------------------------------------------------


def test_refusals(box):
    x, m = exec_end(box), box.end("manage")
    out = box.ask(x, {"op": "run", "argv": ["true"], "timeout_s": 999})
    assert reason(out) == "limit" and detail(out).get("name") in (None, "timeout_s")
    assert reason(box.ask(x, {"op": "dance"})) == "unknown_op"
    assert reason(box.ask(x, {"op": "run"})) == "bad_request"
    assert reason(box.ask(x, {"op": "poll", "run": "run-0000000000000000"})) == "unknown_run"
    for op in ({"op": "narrow"}, {"op": "suspend"}, {"op": "dispose"}):
        assert reason(box.ask(x, op)) == "not_permitted", op                   # management operations
    assert reason(box.ask(m, {"op": "bind"})) in ("not_bindable", "standalone", "bad_request")


def test_duplicate_carries_no_role(box):
    plain = box.dup(box.end("manage"))
    assert reason(box.ask(plain, {"op": "run", "argv": ["true"]})) == "no_scope"
    assert reason(box.ask(plain, {"op": "narrow"})) == "no_scope"


def test_suspend_only_where_the_backend_can(box):
    m = box.end("manage")
    caps = ok(box.ask(m, {"op": "describe"}))["capabilities"]
    out = box.ask(m, {"op": "suspend"})
    if caps.get("suspend"):
        assert ok(out) == {"status": "suspended"}
    else:
        assert reason(out) == "unsupported"


def test_repeat_runs_nothing_again(box):
    x = exec_end(box)
    first = ok(box.ask(x, {"op": "run", "argv": COUNT}, key=3))
    assert first["stdout"]["text"].strip() == "1"
    box.call(x, {"op": "run", "argv": COUNT}, key=3)
    assert box.answer(x, 3, nth=2) == {"ok": first}
    assert ok(box.ask(x, {"op": "run", "argv": COUNT}))["stdout"]["text"].strip() == "2"   # ran once under key 3
    assert reason(box.ask(x, {"op": "run", "argv": ["true"]}, key=3, nth=3)) == "conflict"


# ---- uncertain (§5, §6) --------------------------------------------------------------------------------------------


def test_uncertain_when_the_worker_is_lost_during_a_command(box_composed):
    box = box_composed
    x = exec_end(box)
    ok(box.ask(x, {"op": "run", "argv": ["true"]}))                              # the runtime exists
    k = box.call(x, {"op": "run", "argv": ["sh", "-c", "sleep 4; echo . >> lost"]})
    time.sleep(2)                                                               # the command is running
    box.kill_worker("w1")
    box.start_worker("w2")
    out = box.answer(x, k, timeout=120)
    cid = call_id(out)                                                          # it may have run: never run again
    assert cid in [c["call_id"] for c in ok(box.ask(x, {"op": "unsettled"}))["calls"]]
    seen = ok(box.ask(x, {"op": "check_effect", "call_id": cid, "disposition": "not_happened"}))
    assert seen["allowed"] is False                                             # no evidence: not allowed
    assert reason(box.ask(box.dup(x), {"op": "check_effect", "call_id": cid, "disposition": "happened"})) \
        in ("no_scope", "unknown_call")


# ---- §8 lifecycle: dispose, ends given back, late answers ---------------------------------------------------------


def test_stop_notice_is_ignored(box):
    box.send(box.end("manage"), {"p": "stop"})
    assert kind(box.ask(exec_end(box), {"op": "run", "argv": ["true"]})) == "ok"


def test_dispose(box):
    m, x = box.end("manage"), exec_end(box)
    ok(box.ask(x, {"op": "run", "argv": ["true"]}))
    out = box.ask(m, {"op": "dispose"})
    if kind(out) == "ok":
        d = out["ok"]
        assert d["disposed"] is True and d["processes"] == "ended" and d["home"] in ("deleted", "kept")
    else:
        call_id(out)                                                            # absence not confirmed: uncertain
    after = box.ask(x, {"op": "run", "argv": ["true"]})
    assert refused(after, "disposed"), after


def test_dispose_before_any_runtime(box):
    d = ok(box.ask(box.end("manage"), {"op": "dispose"}))
    assert d["disposed"] is False and d["processes"] is None and d["home"] is None


def test_run_in_flight_is_answered_before_the_release(box_composed):
    """§7: a release starts only when no command is in flight; the command read first is answered."""
    box = box_composed
    m, x = box.end("manage"), exec_end(box)
    k = box.call(x, {"op": "run", "argv": ["sh", "-c", "sleep 2; echo done"]})
    time.sleep(0.5)
    d = box.call(m, {"op": "dispose"})
    r = ok(box.answer(x, k, timeout=60))
    assert r["exit"] == 0 and r["stdout"]["text"] == "done\n"
    assert kind(box.answer(m, d, timeout=60)) in ("ok", "uncertain")


def test_background_run_of_a_returned_end_is_cancelled(box):
    """§2: background runs started through a returned execution end are cancelled; the management end polls such a
    run until it is settled (GAPS.md G7)."""
    m, x = box.end("manage"), exec_end(box)
    run = ok(box.ask(x, {"op": "start", "argv": ["sleep", "30"]}))["run"]
    box.give_back(x)
    p = until(lambda: (p := ok(box.ask(m, {"op": "poll", "run": run})))["status"] != "running" and p, 60, "cancelled")
    assert p["status"] == "cancelled"
