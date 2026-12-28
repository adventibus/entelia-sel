"""MCP, Part I (docs/spec/executors/mcp.md; tool.md for settlement), from outside only.

Roles (contract_impls): ``use`` a bound end with every tool, ``manage`` the management end, ``auth`` a bound Auth end
of ``alice`` (credentials for resource ``mcp``). The server is ``fakes/mcp_fake.py``; ``timeout_s`` 3.
"""

from __future__ import annotations

import hashlib
import json
import time

import pytest

import contract_impls
from contract_forms import call_id, kind, ok, reason, refused, sizes
from contract_harness import until

IMPLS = contract_impls.of("mcp")


def _with_cred(run):
    run.cred = ok(run.ask(run.end("auth"), {"op": "acquireCredential", "resource": "mcp"}))["cred"]
    return run


@pytest.fixture(params=IMPLS, ids=repr)
def mcp(request, system):
    return _with_cred(system(request.param))


@pytest.fixture(params=IMPLS, ids=repr)
def mcp_composed(request, contract):
    """On a real Engine: a call in flight on a Worker while the client goes on (one process cannot show it)."""
    return _with_cred(contract(request.param))


def calls(run) -> list[dict]:
    log = run.dir / "mcp-calls.log"
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def invoke(run, operation: str, **kw) -> dict:
    return {"op": "invoke", "operation": operation, "cred": run.cred, **kw}


# ---- §4 ok shapes ----------------------------------------------------------------------------------------------


def test_describe_has_timed(mcp):
    """§4.1 [v0.1]: `timed` is exactly the shared adoption setting `adopt_ms` (GAPS.md G6)."""
    d = ok(mcp.ask(mcp.end("use"), {"op": "describe"}))
    assert set(d["timed"]) == {"adopt_ms"}


def test_describe_shape(mcp):
    d = ok(mcp.ask(mcp.end("use"), {"op": "describe"}))
    assert {"server", "resource", "list_needs_cred", "ends", "tools_fixed", "effects", "listing"} <= set(d)
    assert d["resource"] == "mcp" and d["ends"] == "bound" and d["tools_fixed"] is False
    e = d["effects"]
    assert e["class"] == "nonrepeatable" and e["effect_free"] == ["list"] and e["reconcile"] is False
    assert "list" in e["repeat_safe"] and e["supersedable"] == []
    sizes(d)                                                               # tool.md §4.3 (C8)
    assert d["listing"] == {"list_op": "list", "operation": "invoke", "name_field": "operation", "input_field": "input",
                            "expect_field": "expect", "answer": "content",
                            "credential": {"resource": "mcp", "field": "cred"}}
    assert ok(mcp.ask(mcp.end("manage"), {"op": "describe"}))["resource"] == "mcp"


def test_list_shape_and_pages(mcp):
    use = mcp.end("use")
    got = ok(mcp.ask(use, {"op": "list", "cred": mcp.cred}))
    names = [t["name"] for t in got["tools"]]
    assert {"echo", "fail", "boom", "die", "slow"} <= set(names)
    for t in got["tools"]:
        assert {"name", "description", "input_schema", "digest"} <= set(t)
        entry = {k: v for k, v in t.items() if k != "digest"}
        canon = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        assert t["digest"] == "sha256:" + hashlib.sha256(canon.encode()).hexdigest()   # §4.1 digest (G8): JCS
    assert isinstance(got["fingerprint"], str) and "next" not in got
    first = ok(mcp.ask(use, {"op": "list", "cred": mcp.cred, "limit": 2}))
    assert len(first["tools"]) == 2 and isinstance(first["next"], str)            # README §7: next iff cut
    rest = ok(mcp.ask(use, {"op": "list", "cred": mcp.cred, "limit": 10, "cursor": first["next"]}))
    assert [t["name"] for t in first["tools"] + rest["tools"]] == names


def test_invoke_outcomes(mcp):
    use = mcp.end("use")
    r = ok(mcp.ask(use, invoke(mcp, "echo", input={"text": "hi"})))
    assert r["content"] == [{"type": "text", "text": "hi"}] and r["structured"] == {"length": 2} and r["error"] is False
    failed = ok(mcp.ask(use, invoke(mcp, "fail")))                                 # README §2 rule 1
    assert failed["error"] is True and failed["content"][0]["text"] == "it failed"
    boom = ok(mcp.ask(use, invoke(mcp, "boom")))                                   # -32603: not proof nothing ran
    assert boom["error"] is True and boom["rpc_error"]["code"] == -32603
    pic = ok(mcp.ask(use, invoke(mcp, "picture")))
    assert pic["content"] == [{"type": "text", "text": "a picture"}]
    assert [(o["index"], o["type"]) for o in pic["omitted"]] == [(1, "image")]       # named, never dropped
    log = calls(mcp)
    assert all(c["cred"] for c in log) and all(c["key"] for c in log)             # §6: _meta.idempotencyKey


# ---- §5 refusals -------------------------------------------------------------------------------------------------


def test_refusals_before_sending(mcp):
    use = mcp.end("use")
    assert reason(mcp.ask(use, {"op": "invoke", "operation": "echo"})) == "bad_credential"
    assert reason(mcp.ask(use, {"op": "invoke", "operation": "echo", "cred": "cred-000000000000000000000000"})) \
        == "bad_credential"
    assert reason(mcp.ask(use, {"op": "invoke", "operation": "echo", "cred": mcp.cred, "input": [1]})) == "bad_request"
    assert reason(mcp.ask(use, {"op": "invoke", "operation": 5, "cred": mcp.cred})) == "bad_request"
    assert reason(mcp.ask(use, invoke(mcp, "echo", expect="sha256:" + "0" * 64))) == "tool_changed"
    assert calls(mcp) == []                                                       # nothing was sent
    out = mcp.ask(use, invoke(mcp, "bad"))
    assert reason(out) == "invalid_params"                                        # -32602: the tool did not run
    assert reason(mcp.ask(use, {"op": "nap"})) == "unknown_op"


def test_expect_matching_digest_calls(mcp):
    use = mcp.end("use")
    digest = next(t["digest"] for t in ok(mcp.ask(use, {"op": "list", "cred": mcp.cred}))["tools"] if t["name"] == "echo")
    assert ok(mcp.ask(use, invoke(mcp, "echo", input={"text": "x"}, expect=digest)))["error"] is False


# ---- §3 authority ------------------------------------------------------------------------------------------------


def test_plain_duplicate_is_unbound(mcp):
    plain = mcp.dup(mcp.end("use"))
    for req in ({"op": "describe"}, {"op": "list", "cred": mcp.cred}, invoke(mcp, "echo"), {"op": "derive"}):
        assert reason(mcp.ask(plain, req)) == "unbound", req


def test_narrowed_end(mcp):
    use = mcp.end("use")
    narrow = ok(mcp.ask(use, {"op": "narrow", "tools": ["echo"]}))["ep"]
    assert ok(mcp.ask(narrow, {"op": "describe"}))["narrowed"] == ["echo"]
    assert [t["name"] for t in ok(mcp.ask(narrow, {"op": "list", "cred": mcp.cred}))["tools"]] == ["echo"]
    assert ok(mcp.ask(narrow, invoke(mcp, "echo", input={"text": "a"})))["error"] is False
    assert reason(mcp.ask(narrow, invoke(mcp, "fail"))) == "not_permitted"
    wider = ok(mcp.ask(narrow, {"op": "narrow", "tools": ["echo", "fail"]}))["ep"]  # a name it lacks is left out
    assert ok(mcp.ask(wider, {"op": "describe"}))["narrowed"] == ["echo"]
    assert reason(mcp.ask(mcp.dup(narrow), invoke(mcp, "echo"))) == "unbound"      # never regains the full set
    assert reason(mcp.ask(use, {"op": "narrow", "tools": []})) == "bad_request"


def test_management_end(mcp):
    m = mcp.end("manage")
    assert reason(mcp.ask(m, invoke(mcp, "echo"))) == "not_permitted"
    assert reason(mcp.ask(m, {"op": "list", "cred": mcp.cred})) == "not_permitted"


# ---- §7 repeats ----------------------------------------------------------------------------------------------------


def test_repeat_and_conflict(mcp):
    use = mcp.end("use")
    first = mcp.ask(use, invoke(mcp, "echo", input={"text": "once"}), key=4)
    mcp.call(use, invoke(mcp, "echo", input={"text": "once"}), key=4)
    assert mcp.answer(use, 4, nth=2) == first and len(calls(mcp)) == 1
    assert reason(mcp.ask(use, invoke(mcp, "echo", input={"text": "two"}), key=4, nth=3)) == "conflict"


# ---- uncertain and settlement --------------------------------------------------------------------------------------


@pytest.mark.parametrize("tool,inp", [("die", {}), ("slow", {"s": 10})])
def test_uncertain_when_no_usable_answer(mcp, tool, inp):
    use = mcp.end("use")
    cid = call_id(mcp.ask(use, invoke(mcp, tool, input=inp), timeout=90))
    assert len([c for c in calls(mcp) if c["tool"] == tool]) == 1               # never sent again by itself
    assert [c["call_id"] for c in ok(mcp.ask(use, {"op": "unsettled"}))["calls"]] == [cid]
    assert ok(mcp.ask(use, {"op": "check_effect", "call_id": cid, "disposition": "happened"}))["basis"] == "statement"
    no = ok(mcp.ask(use, {"op": "check_effect", "call_id": cid, "disposition": "not_happened", "evidence": "looked"}))
    # tool.md §4.2: `not_happened` with evidence only as `inspected`, while fenced (a gone process is a fence)
    if no["allowed"]:
        assert no["basis"] == "inspected" and no["fenced"] is not None, no
    else:
        assert no["why"] in ("may_still_complete", "evidence_required"), no
    assert reason(mcp.ask(use, {"op": "reconcile", "call_id": cid})) in ("unknown_op", "unsupported")
    res = ok(mcp.ask(use, {"op": "resolver", "calls": [cid], "rights": ["check"]}))["ep"]
    assert ok(mcp.ask(res, {"op": "check_effect", "call_id": cid, "disposition": "happened"}))["allowed"] is True
    assert reason(mcp.ask(res, invoke(mcp, "echo"))) == "not_permitted"           # a resolver only settles
    assert reason(mcp.ask(res, {"op": "record_resolution", "call_id": cid, "resolution": {}})) == "not_permitted"


# ---- §8 lifecycle --------------------------------------------------------------------------------------------------


def test_stop_only_through_the_management_end(mcp):
    use = mcp.end("use")
    mcp.send(use, {"p": "stop"})
    assert kind(mcp.ask(use, invoke(mcp, "echo", input={"text": "a"}))) == "ok"
    mcp.send(mcp.end("manage"), {"p": "stop"})
    out = mcp.answered_or_returned(use, mcp.call(use, invoke(mcp, "echo", input={"text": "b"})))
    assert out is None or refused(out, "ending"), out
    mcp.wait_gone("mcp")


def test_call_in_flight_is_answered_after_stop(mcp_composed):
    mcp = mcp_composed
    use = mcp.end("use")
    k = mcp.call(use, invoke(mcp, "slow", input={"s": 2}))
    until(lambda: calls(mcp), 30, "the call reached the server")
    mcp.send(mcp.end("manage"), {"p": "stop"})
    assert ok(mcp.answer(use, k))["content"] == [{"type": "text", "text": "slept"}]
    out = mcp.answered_or_returned(use, mcp.call(use, invoke(mcp, "echo", input={"text": "c"})))
    assert out is None or refused(out, "ending"), out
    time.sleep(0)
