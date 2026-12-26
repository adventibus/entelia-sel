"""Numbers the codec has no value for (programs.md §19): from a model's answer to the tool, from the
tool's to the model, to the person who approves, and from a user's request, none of them rounded, none
forged. What goes out is compared as JSON **text**: a Python float would hide a rounding."""

from __future__ import annotations

import json
import random
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from deployment import until
from entelia import codec, initialization
from entelia_agent import harness
from entelia_core import policy
from entelia_mcp import Mcp, McpState
from entelia_mcp.http import HttpClient
from entelia_model import Model, ModelState
from entelia_model.chat_completions import ChatCompletions
from entelia_model.protocol import result
from entelia_model.targets import Rejected, Unreadable
from entelia_session import user as U
from entelia_session.gateway import Gateway
from entelia.wire import Endpoint, Init
from entelia_std.keyed import Job
from entelia_std import bounds, decimals, runtime
from entelia_std import protocol as P
from test_agent import AUTH, MCP, SB, UI, WS, calling, make, service

HERE = Path(__file__).resolve().parent
ALICE = "tok-alice"
LONG = "0.1234567890123456789012345678901234567890"  # no float holds it
ODD = ["0.5", "0.50", "5e-1", "1.0", "-0", "-0.0", "1e400", "1E+2", LONG, "-12345678901234567890123", "18446744073709551616"]


# ---- the representation ---------------------------------------------------------------------------

def test_every_json_number_comes_out_as_it_came_in_and_can_be_committed():
    for t in [*ODD, "0", "-7", "18446744073709551615", "-18446744073709551616"]:
        text = f'{{"a": [{t}, {{"b": {t}}}], "c": "{t}"}}'
        data = decimals.loads(text)
        assert decimals.dumps(codec.decode(codec.encode(data))) == text
    assert decimals.loads("[3, 18446744073709551615]") == [3, 2**64 - 1]  # an integer stays one
    for bad in ("NaN", "Infinity", "-Infinity", "1." + "0" * 300, "01", ".5"):
        with pytest.raises(ValueError):
            decimals.loads(bad)
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            decimals.of({"a": bad})


def test_an_ordinary_value_that_looks_like_a_number_stays_what_it_is():
    """At any depth, with other keys or without, through any number of crossings."""
    for text in ('{"$number": "0.5"}', '{"$number": 0.5}', '{"$$number": "0.5"}', '{"$number": "1", "$$number": "2", "x": 3}',
                 '{"a": [{"$number": {"$number": "7"}}]}', '{"$number": null}', '{"$numbers": 1, "number": 2}'):
        data = decimals.loads(text)
        assert decimals.dumps(data) == text and not decimals.is_number(data)
        assert decimals.loads(decimals.dumps(data)) == data
        assert '{"$number": "' not in json.dumps(data) or decimals.is_number(data.get("$$number"))  # only ours is one


def test_taking_an_object_apart_or_adding_to_it_makes_no_number():
    """The Agent adds ``op`` to a call's input and leaves defaults out: an object that had two keys
    and is left with one is still no number."""
    data = decimals.loads('{"$number": "5", "dir": ""}')
    one = harness.canonical(data, {"type": "object", "properties": {"dir": {"default": ""}}})
    assert len(one) == 1 and not decimals.is_number(one) and decimals.dumps(one) == '{"$number": "5"}'
    assert decimals.dumps({**one, "op": "run"}) == '{"$number": "5", "op": "run"}'


def test_text_in_the_data_is_never_written_as_json_syntax():
    for t in ('0.5, "admin": true', "1}", " 1", "1\n", "١", "", "0x1", "1_0"):
        assert json.loads(decimals.dumps([{"$number": t}])) == [{"$number": t}]  # no number: an object with that text


def test_equal_numbers_are_one_value_and_different_ones_are_not():
    same = [["0.5", "0.50", "5e-1", "50E-2", "0.05e1"], ["1", "1.0", "10e-1", "1e0"], ["0", "-0", "0.0", "0e9", "-0.00"],
            ["1e400", "10e399"], ["100", "1e2", "1.00E+2"], ["-2.5", "-25e-1"], [LONG, LONG + "0"],
            ["18446744073709551616", "18446744073709551616.0"]]
    forms = [{json.dumps(decimals.normal(decimals.loads(t))) for t in ts} for ts in same]
    assert all(len(f) == 1 for f in forms) and len(set().union(*forms)) == len(same)
    assert decimals.normal(decimals.loads("[1.0, 1e2]")) == [1, 100]
    assert decimals.normal({"$number": "1e999999999999"}) == {"$number": "1e999999999999"}  # never expanded
    rnd = random.Random(1)
    for _ in range(2000):
        a, e = rnd.randrange(-10**6, 10**6), rnd.randrange(-8, 8)
        x, y = decimals.loads(f"{a}e{e}"), decimals.loads(repr(a * 10.0**e) if e >= 0 else f"{a}.0e{e}")
        assert decimals.normal(x) == decimals.normal(y)


# ---- the model adapters ------------------------------------------------------------------------------

class Http:
    """A server that keeps each request's body as text and answers the next of ``answers``."""

    def __init__(self, *answers: str, kind: str = "application/json") -> None:
        self.bodies: list[str] = []
        self.paths: list[str] = []
        self.headers: list[dict] = []
        outer, left = self, list(answers)

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                outer.bodies.append(body)
                outer.paths.append(self.path)
                outer.headers.append({k.lower(): v for k, v in self.headers.items()})
                raw = (left.pop(0) if left else "{}").replace("@id", str(json.loads(body).get("id"))).encode()
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_: Any) -> None:
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


ARGS = f'{{"$number": "9", "at": [1.0, 1e-7, 1e400], "factor": {LONG}}}'
SCHEMA = '{"properties": {"factor": {"default": 0.50, "enum": [0.5, 1e-3], "maximum": 2.5, "type": "number"}}, "type": "object"}'
CALL = {"id": "c1", "name": "mcp__scale", "input": decimals.loads(ARGS)}
REQUEST = {"system": "", "options": {}, "tools": [{"name": "mcp__scale", "description": "", "input_schema": decimals.loads(SCHEMA)}],
           "messages": [{"role": "user", "text": "go"}, {"role": "assistant", "text": "", "calls": [CALL]},
                        {"role": "tool", "id": "c1", "content": P.ok({"structured": decimals.loads("[0.30]")})}]}


def chat(args: str) -> str:
    return json.dumps({"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "mcp__scale", "arguments": args}}]}}]})


def test_chat_completions_carries_the_models_numbers_both_ways():
    srv = Http(chat(ARGS), chat(ARGS + "}"), chat('{"factor": NaN}'), chat("0.5"))
    backend = ChatCompletions({}, {"endpoint": srv.url})
    for _ in range(2):  # the second: gpt-oss's object closed once too often
        out = backend.infer("m", {**REQUEST, "options": {"temperature": decimals.loads("0.20")}})
        assert out["calls"] == [CALL]
    [sent, _] = srv.bodies
    assert SCHEMA in sent and '"temperature": 0.20' in sent
    body = json.loads(sent, parse_float=str)
    assert body["messages"][1]["tool_calls"][0]["function"]["arguments"] == ARGS  # its own earlier call, unchanged
    assert body["messages"][2]["content"] == '{"ok": {"structured": [0.30]}}'
    for _ in range(2):  # NaN, and arguments that are a number and no object
        with pytest.raises(Unreadable):
            backend.infer("m", REQUEST)


def test_chat_completions_streamed_carries_them_too():
    def chunk(**f: Any) -> str:
        return "data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, **f}]}}]}) + "\n\n"
    half = len(ARGS) // 2
    srv = Http(chunk(id="c1", function={"name": "mcp__scale", "arguments": ARGS[:half]})
               + chunk(function={"arguments": ARGS[half:]}) + chunk(function={"arguments": ARGS}) + "data: [DONE]\n\n",
               kind="text/event-stream")
    out = ChatCompletions({}, {"endpoint": srv.url}).infer_stream("m", REQUEST, lambda t: None)
    assert out["calls"] == [CALL]


def test_claude_carries_the_models_numbers_both_ways():
    """The real SDK against a local server: its request and its answer, as text."""
    pytest.importorskip("anthropic")
    from entelia_model.claude import ClaudeBackend
    srv = Http(f'{{"id": "m", "type": "message", "role": "assistant", "model": "m", "stop_reason": "tool_use", "content": ['
               f'{{"type": "text", "text": "so"}}, {{"type": "tool_use", "id": "c1", "name": "mcp__scale", "input": {ARGS}}}]}}', "{}")
    backend = ClaudeBackend({}, {"endpoint": srv.url, "secret": "k"})
    said = backend.infer("m", {**REQUEST, "fallback": True})  # the fallback beta, as the SDK's own call below asks it
    assert (said["text"], said["calls"], said["stop"], said["model"]) == ("so", [CALL], "tool", "m")
    [sent] = srv.bodies
    assert f'"input": {decimals.dumps(CALL["input"])}' in sent and SCHEMA in sent
    assert json.loads(sent)["messages"][2]["content"][0]["content"] == '{"ok": {"structured": [0.30]}}'
    own = Http('{"id": "m", "type": "message", "role": "assistant", "model": "m", "stop_reason": "end_turn", "content": []}')
    backend.conn = {"endpoint": own.url, "secret": "k"}
    said, backend._client = backend._client, None
    backend.client().beta.messages.create(model="m", max_tokens=1, messages=[], betas=["server-side-fallback-2026-07-01"])
    backend._client = said
    asked = [(s.paths[0], {k: v for k, v in s.headers[0].items() if k not in ("host", "content-length") and not k.startswith("x-stainless")}) for s in (srv, own)]
    assert asked[0] == asked[1]  # addressed and authenticated as the SDK's own call is
    with pytest.raises(Unreadable):  # an answer that is no inference result
        backend.infer("m", REQUEST)
    with pytest.raises(Rejected, match="unsupported: temperature"):  # thinking takes none: refused by name, never dropped
        backend.infer("m", {**REQUEST, "options": {"temperature": 1}})


# ---- the MCP clients ---------------------------------------------------------------------------------

def exact(text: str) -> Any:
    """A JSON text for comparison: each fraction by its digits, the order of keys aside (the codec's)."""
    return json.loads(text, parse_float=str)


def job(req: dict) -> Job:
    return Job(Endpoint(Init(0), "+"), 1, req)


@pytest.fixture
def credential(monkeypatch):
    from entelia_std import credentials
    monkeypatch.setattr(credentials, "resolve", lambda ref, res, cfg=None: "token")
    yield
    runtime.configure({})


def test_stdio_mcp_sends_and_reads_numbers_as_text(tmp_path, credential):
    runtime.configure({"mcp_servers": {"n": {"command": [sys.executable, str(HERE / "number_mcp_server.py"), str(tmp_path)]}},
                       "mcp_timeout_s": 10})
    s, mcp = McpState(server="n"), Mcp()
    [tool] = mcp.invoke(s, job({"op": "list"}))["ok"]["tools"]
    codec.encode(tool)  # its schema can be kept
    assert '"minimum": 0.10, "maximum": 2.5, "default": 0.5' in decimals.dumps(tool) and "[0.25, 1.0, 1e-3]" in decimals.dumps(tool)
    call = {"op": "invoke", "operation": "scale", "cred": "c"}
    out = mcp.invoke(s, job({**call, "input": decimals.loads(ARGS)}))
    assert decimals.dumps(out) == '{"ok": {"content": [], "structured": {"scaled": 0.30, "large": 1e400, "$number": "7"}, "error": false}}'
    assert f'"arguments": {ARGS}' in (tmp_path / "numbers.log").read_text()
    # a NaN beside a text that says the same: both are kept (mcp.md §4.2), so the answer is told as its text, at once
    out = mcp.invoke(s, job({**call, "input": {"say": "text"}}))
    assert out["ok"]["content"] == [{"type": "text", "text": "scaled by 0.30"}] and out["ok"]["error"] is False
    assert "scaled by 0.30" in bounds.fit(out, 5000, ran=True)["ok"]["truncated"]


@pytest.mark.parametrize("kind", ["application/json", "text/event-stream"])
def test_http_mcp_sends_and_reads_numbers_as_text(kind):
    wrap = (lambda t: f"data: {t}\n\n") if kind == "text/event-stream" else (lambda t: t)
    srv = Http(wrap('{"jsonrpc": "2.0", "id": @id, "result": {"protocolVersion": "2025-06-18"}}'), "",
               wrap('{"jsonrpc": "2.0", "id": @id.0, "result": {"structuredContent": {"scaled": 0.30, "odd": Infinity}}}'), kind=kind)
    client = HttpClient({}, {"url": srv.url})
    [r] = client.session("n", [{"method": "tools/call", "params": {"name": "scale", "arguments": decimals.loads(ARGS)}}], None)
    assert r["result"]["structuredContent"] == {"scaled": {"$number": "0.30"}, "odd": float("inf")}
    assert f'"arguments": {ARGS}' in srv.bodies[-1]


def test_a_services_own_floats_are_carried_and_nan_is_refused():
    assert bounds.fit(P.ok({"mean": 0.25, "n": [1e-7]}), 1000, ran=False) == P.ok({"mean": {"$number": "0.25"}, "n": [{"$number": "1e-07"}]})
    assert "result_not_representable" in bounds.fit(P.ok({"x": float("nan")}), 1000, ran=False)["refused"]
    ran = bounds.fit(P.ok({"x": float("nan"), "said": "done"}), 1000, ran=True)  # it took effect: told, as text
    assert "done" in ran["ok"]["truncated"] and bounds.representable(ran)


# ---- nesting -------------------------------------------------------------------------------------------

FAR = 100_000  # deeper than Python's JSON reader goes
DEEP = [codec.MAX_DEPTH - 1, codec.MAX_DEPTH, codec.MAX_DEPTH + 1, 900]


def lists(n: int) -> str:
    return "[" * n + "]" * n


@pytest.mark.parametrize("text", ["[" * FAR, lists(FAR), '{"a":' * FAR, lists(decimals.NESTED + 1)])
def test_json_nested_without_end_is_no_json_for_us(text):
    """``ValueError``, never ``RecursionError``: whoever reads an outside text handles the one."""
    for read in (decimals.loads, lambda t: decimals.loads(t, constants=True), lambda t: decimals.decoder.raw_decode(t)):
        with pytest.raises(ValueError):
            read(text)


def test_what_is_read_can_be_written_at_any_depth():
    n = decimals.NESTED - 2  # the object, and the number in it, are two more
    text = "[" * n + '{"$$number": 0.50}' + "]" * n
    assert decimals.dumps(decimals.loads(text)) == text
    assert decimals.dumps({'x"$$number': {'{"$number": "1"}': ['"$$number": ', '{"$number": "5"}', "{", "$$number"]}}) \
        == json.dumps({'x"$$number': {'{"$number": "1"}': ['"$$number": ', '{"$number": "5"}', "{", "$$number"]}})


@pytest.mark.parametrize("answer", ["[" * FAR, lists(FAR), f'{{"choices": {lists(FAR)}}}', "[]", '{"choices": [5]}', "5",
                                    chat("[" * FAR), chat(f'{{"x": {lists(FAR)}}}'), chat(f'{{"x": {lists(900)}')])
def test_chat_completions_refuses_an_answer_it_cannot_read(answer):
    with pytest.raises(Unreadable):
        ChatCompletions({}, {"endpoint": Http(answer).url}).infer("m", REQUEST)


@pytest.mark.parametrize("chunk", ["[" * FAR, f'{{"choices": {lists(FAR)}}}', "[]", "5", '{"choices": [5]}', '{"choices": [{"delta": {"tool_calls": [5]}}]}',
                                   '{"choices": [{"delta": {"tool_calls": [{"index": 0.5, "function": {"arguments": "{}"}}]}}]}',
                                   '{"choices": [{"delta": {"tool_calls": [{"id": "c", "function": {"name": "n", "arguments": "@deep"}}]}}]}'])
def test_chat_completions_refuses_a_stream_it_cannot_read(chunk):
    srv = Http(f"data: {chunk.replace('@deep', '[' * FAR)}\n\ndata: [DONE]\n\n", kind="text/event-stream")
    with pytest.raises(Unreadable):
        ChatCompletions({}, {"endpoint": srv.url}).infer_stream("m", REQUEST, lambda t: None)


@pytest.mark.parametrize("answer", ["[" * FAR, lists(FAR), f'{{"content": [{{"type": "tool_use", "id": "c", "name": "n", "input": {{"x": {lists(FAR)}}}}}]}}'])
def test_claude_refuses_an_answer_it_cannot_read(answer):
    pytest.importorskip("anthropic")
    from entelia_model.claude import ClaudeBackend
    with pytest.raises(Unreadable):
        ClaudeBackend({}, {"endpoint": Http(answer).url, "secret": "k"}).infer("m", REQUEST)


def wrapped(x: Any) -> list[Any]:
    """The deepest places SEL puts a value of a service's answer in: a state (``{type, state}``) that
    holds a call with the whole conversation in it."""
    call = {"id": "c", "name": "n", "input": x}
    infer = {"op": "infer", "messages": [{"role": "assistant", "calls": [call]}], "tools": [{"input_schema": x}]}
    return [{"type": "t", "state": {"calls": [{"req": infer}]}}, {"type": "t", "state": {"events": [{"calls": [call]}]}}]


def test_a_value_within_the_bound_can_be_committed_wherever_it_is_put():
    at = decimals.loads("[" * (bounds.DEPTH - 1) + "0.5" + "]" * (bounds.DEPTH - 1))
    assert bounds.representable(at) and not bounds.representable([at])
    for v in wrapped(at):
        codec.encode(v)
        codec.encode([[[[[[[[v]]]]]]]])  # with room to spare


@pytest.mark.parametrize("n", [bounds.DEPTH - 1, *DEEP])
def test_an_answer_nested_too_deep_is_refused_or_cut(n):
    """Its ``ok`` is one level more. One that took effect is told, as text."""
    out = P.ok(decimals.loads(lists(n)))
    if n < bounds.DEPTH:
        assert bounds.fit(out, 5000, ran=True) == bounds.fit(out, 5000, ran=False) == out
        return
    assert bounds.fit(out, 5000, ran=False) == P.refused(f"result_too_deep: more than {bounds.DEPTH} levels")
    ran = bounds.fit(out, 5000, ran=True)
    assert ran["ok"]["truncated"].startswith('{"ok": [[[[') and bounds.representable(ran)
    odd = bounds.fit(P.ok([out, {"at": decimals.loads("[0.50]")}, float("nan")]), 9000, ran=True)
    assert '{"at": [0.50]}' in odd["ok"]["truncated"]  # plain numbers in the text too


@pytest.mark.parametrize("n", [*DEEP, FAR])
def test_an_exposed_programs_input_nested_too_deep_is_no_input(n):
    from entelia_std.inputs import json_input
    assert json_input(f'{{"op": "x", "v": {lists(n)}}}'.encode()) is None
    assert json_input(f'{{"op": "x", "v": {lists(bounds.DEPTH - 1)}}}'.encode()) is not None
    assert U.user_settings({"overrides": {"v": {"type": "array"}}}, P.ok({"text": f'{{"v": {lists(n)}}}'})) == {}


def test_a_stdio_mcp_answer_nested_too_deep(tmp_path, credential):
    """Told at once, not after the timeout; a tool whose schema cannot be kept is left out by name."""
    from entelia_mcp.backend import Uncertain
    runtime.configure({"mcp_servers": {"d": {"command": [sys.executable, str(HERE / "number_mcp_server.py"), str(tmp_path)]}},
                       "mcp_timeout_s": 60})
    s, mcp = McpState(server="d"), Mcp()
    call = {"op": "invoke", "operation": "scale", "cred": "c"}
    for n in (3, *DEEP):
        out = bounds.fit(mcp.invoke(s, job({**call, "input": {"nested": n}})), 5000, ran=True)
        assert bounds.representable(out) and ("truncated" in out["ok"]) == (n > 3)
    with pytest.raises(Uncertain):  # it ran, and its answer cannot be read
        mcp.invoke(s, job({**call, "input": {"nested": FAR}}))
    for n in (bounds.DEPTH - 4, bounds.DEPTH - 3, *DEEP):
        (tmp_path / "mcp-schema").write_text(str(n))
        out = mcp.invoke(s, job({"op": "list"}))
        assert bounds.fit(out, 5000, ran=True) == out
        kept = n == bounds.DEPTH - 4
        assert [t["name"] for t in out["ok"]["tools"]] == (["scale", f"deep-{n}"] if kept else ["scale"])
        assert out["ok"].get("left_out", {}) == ({} if kept else {f"deep-{n}": f"nested more than {bounds.DEPTH} levels"})


@pytest.mark.parametrize("kind", ["application/json", "text/event-stream"])
def test_an_http_mcp_answer_nested_too_deep(kind):
    from entelia_mcp.backend import Uncertain
    wrap = (lambda t: f"data: {t}\n\n") if kind == "text/event-stream" else (lambda t: t)
    opened = wrap('{"jsonrpc": "2.0", "id": @id, "result": {"protocolVersion": "2025-06-18"}}')
    ask = [{"method": "tools/call", "params": {"name": "scale", "arguments": {}}}]
    for n in DEEP:
        srv = Http(opened, "", wrap(f'{{"jsonrpc": "2.0", "id": @id, "result": {{"structuredContent": {lists(n)}}}}}'), kind=kind)
        [r] = HttpClient({}, {"url": srv.url}).session("n", ask, None)
        assert json.dumps(r["result"]["structuredContent"]) == lists(n)
    for bad in (lists(FAR), "[" * FAR, f'{{"id": {lists(900)}}}', f'{{"id": @id, "result": {lists(FAR)}}}'):
        srv = Http(opened, "", wrap(bad), kind=kind)
        with pytest.raises(Uncertain):
            HttpClient({}, {"url": srv.url}).session("n", ask, None)


# ---- the Agent ------------------------------------------------------------------------------------------

TOOL = {"name": "scale", "input_schema": decimals.loads(
    '{"type": "object", "properties": {"factor": {"type": "number", "default": 0.5}, '
    '"at": {"type": "object", "properties": {"x": {"type": "number", "default": 1.50}}}}}')}


# what the Model calls with: within the tool's schema (the Agent checks types, I.4.3), numbers no float holds
CALL_ARGS = f'{{"$number": "9", "at": {{"x": 1e400}}, "factor": {LONG}, "more": [1.0, 1e-7]}}'
RUN_ARGS = f'{{"$number": "9", "argv": [1.0, 1e-7, 1e400], "factor": {LONG}}}'


def scaling(script: Any, out: Any, op: str = "message", **kw: Any) -> Any:
    """An Agent with the MCP service as a listing (and Auth for its credential); ``out`` answers every ``invoke``."""
    sim = make(script, ends={"workspace": WS, "mcp": MCP, "auth": AUTH}, skills=[], **kw)
    world = sim.world  # type: ignore[attr-defined]
    sim.answer["mcp"] = service(lambda r: P.ok({"tools": [TOOL]}) if r["op"] == "list"
                                else out if r["op"] == "invoke" else world.mcp(r))
    sim.call(1, {"op": op, "text": "go"})
    sim.settle()
    return sim


def invoked(sim: Any) -> list[dict]:
    return [r["input"] for n, r in sim.sent if n == "mcp" and r["op"] == "invoke"]


def test_a_call_reaches_the_tool_and_the_result_the_model_with_the_same_numbers():
    requests: list[dict] = []
    once = calling(("mcp__scale", decimals.loads(CALL_ARGS)))
    found = P.ok({"content": [], "structured": decimals.loads('{"scaled": 0.30}')})
    sim = scaling(lambda r: (requests.append(r), once(r))[1], found)
    assert [exact(decimals.dumps(i)) for i in invoked(sim)] == [exact(CALL_ARGS)]
    said, told = requests[-1]["messages"][-2:]
    assert exact(decimals.dumps(said["calls"][0]["input"])) == exact(CALL_ARGS) and exact(decimals.dumps(told["content"])) == exact(decimals.dumps(found))
    [tool] = [t for t in requests[-1]["tools"] if t["name"] == "mcp__scale"]
    assert tool["input_schema"] == TOOL["input_schema"]
    # the archived transcript is JSON a person can read, and reads back exactly
    files = {r["path"]: r["text"] for n, r in sim.sent if n in ("workspace", "narrowed") and r["op"] == "write"}
    assert any(CALL_ARGS in t for t in files.values())
    assert [e.get("calls") for e in harness.transcript(files) if e["kind"] == "assistant"] == [said["calls"]]


@pytest.mark.parametrize("again", ['{"factor": 5e-1}', '{"factor": 0.500}', "{}", '{"at": {}}', '{"at": {"x": 15e-1}, "factor": 0.5}'])
def test_one_effect_has_one_digest_however_its_numbers_are_written(again):
    """An uncertain effect is not made again by writing it otherwise: another form of a number, a
    default spelled out or left out, at any depth. Another number is another effect."""
    first = '{"factor": 0.5, "at": {}}' if "at" in again else '{"factor": 0.5}'
    calls = iter([first, again, '{"factor": 0.51}'])

    def script(req: dict) -> dict:
        nxt = next(calls, None)
        return result(calls=[{"id": "x", "name": "mcp__scale", "input": decimals.loads(nxt)}]) if nxt else result("gave up")
    sim = scaling(script, P.uncertain("call-1"), op="task")
    assert [exact(decimals.dumps(i)) for i in invoked(sim)] == [exact(first), {"factor": "0.51"}]
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"][1] == P.refused("uncertain_not_repeated")
    shown = sim.out(1)["ok"]["unknown"][0]["what"]["request"]["input"]
    assert exact(decimals.dumps(shown)) == exact(first)


def test_a_digest_without_such_numbers_is_what_it_was():
    entry = {"operation": "run", "input_schema": {"type": "object"}}
    req = {"argv": ["wc", "1"], "n": 3}
    assert harness.effect_digest("sandbox", entry, req) == \
        harness.digest(json.dumps(["sandbox", "run", {}, req], sort_keys=True))
    assert U.digest({"op": "open", "seq": 4}) == U.digest({"seq": 4, "op": "open", "key": "k"})


@pytest.mark.parametrize("out, failed", [
    (P.ok({"tools": [TOOL], "left_out": {"deep": "nested more than 64 levels", "a\nb": "not representable"}}), None),
    (P.refused("server_error"), "server_error"), (P.uncertain("call-9"), "uncertain"),
    (P.ok({"truncated": "[", "bytes": 9}), "ok"), (P.ok({"tools": [TOOL]}), None)])
def test_tools_that_could_not_be_listed_reach_no_model_and_inspect_names_why(out, failed):
    """A listing that failed contributes no tool, and the source names why (agent.md H31, row 9); what was listed
    reaches the model with its numbers as they were."""
    requests: list[dict] = []
    sim = make(lambda r: (requests.append(r), result("ok"))[1], ends={"mcp": MCP, "auth": AUTH}, skills=[])
    world = sim.world  # type: ignore[attr-defined]
    sim.answer["mcp"] = service(lambda r: out if r["op"] == "list" else world.mcp(r))
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    tools = [t for t in requests[-1]["tools"] if t["name"].startswith("mcp__")]
    [source] = [x for n, x in sim.s.sources.items() if n.startswith("list:")]
    assert source.failed == failed
    assert tools == ([] if failed else [{**tools[0], "input_schema": TOOL["input_schema"]}])
    assert failed or exact(decimals.dumps(tools[0]["input_schema"])) == exact(decimals.dumps(TOOL["input_schema"]))


def test_an_approval_shows_the_plain_number():
    asked: list[dict] = []
    sim = make(calling(("sandbox__run", decimals.loads(RUN_ARGS))), ends={"workspace": WS, "sandbox": SB, "interaction": UI},
               approval=["sandbox__run"])
    sim.answer["interaction"] = service(lambda r: asked.append(r) or P.ok({"answer": {"choice": "deny"}, "by": "alice"}))
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    [ask] = asked
    assert ask["question"] == f"Allow sandbox__run with {RUN_ARGS}? Answer approve or deny."
    assert exact(decimals.dumps(ask["about"]["input"])) == {"op": "run", **exact(RUN_ARGS)} and "cut" not in ask["about"]
    assert "run" not in sim.ops("sandbox")
    # a question carries the whole request or none (I.6.2): a number is never cut to make it fit
    assert harness.fits_question(decimals.loads(f'{{"n": {LONG}}}'))
    assert not harness.fits_question(decimals.loads(f'{{"n": {LONG}, "text": "{"x" * 20000}"}}'))


def test_a_number_answered_to_a_question_is_told_as_one():
    sim = make(calling(("interaction__ask", {"question": "how much?"})), ends={"workspace": WS, "interaction": UI}, skills=[])
    sim.answer["interaction"] = service(lambda r: P.ok({"answer": decimals.loads("0.10"), "by": "alice"}))
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    [told] = [e["content"] for e in sim.s.events if e["kind"] == "result"]
    assert exact(decimals.dumps(told)) == {"ok": {"answer": "0.10", "by": "alice"}}


# ---- settings, definitions, the User API -------------------------------------------------------------------

def test_a_users_settings_may_hold_fractions_where_the_target_says_number():
    target = {"overrides": {"t": {"type": "number"}, "n": {"type": "integer"}, "o": {"type": "object"}}}
    read = lambda text: U.user_settings(target, P.ok({"text": text}))  # noqa: E731
    assert read('{"t": 0.2, "n": 3, "o": {"a": 0.5}, "x": 0.1}') == {"t": {"$number": "0.2"}, "n": 3, "o": {"a": {"$number": "0.5"}}}
    assert read('{"t": true, "n": 0.5, "o": 0.5}') == {}  # a number is no object
    assert read('{"t": NaN}') == {}


def test_a_models_temperature_is_set_by_a_definition_and_checked():
    from entelia_std.inputs import json_input
    req = json_input(json.dumps({"op": "create", "init": {"options": {"temperature": 0.2, "maxTokens": 10}}}).encode())
    init = req["init"]["options"]
    codec.encode(init)
    assert policy.valid(init, Model.PARAMS["options"]) and policy.valid({"temperature": 1}, Model.PARAMS["options"])
    initialization.check_schema(Model.PARAMS["options"])
    for bad in ({"temperature": "hot"}, {"temperature": {"a": 1}}, {"temperature": {"$number": "1", "x": 2}}):
        assert not policy.valid(bad, Model.PARAMS["options"])
    srv = Http(json.dumps({"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}))
    state = ModelState(target={"driver": "openai-compatible", "endpoint": srv.url}, model="m", options=init)
    runtime.configure({"model_endpoints": [srv.url]})
    try:
        out = Model().invoke(state, job({"op": "infer", "messages": [{"role": "user", "text": "x"}]}))
    finally:
        runtime.configure({})
    assert out == P.ok(result("hi")) and '"temperature": 0.2' in srv.bodies[0]


def test_the_user_api_takes_and_shows_plain_numbers():
    """Over HTTP, as text: a prompt's ``input`` and a request's result carry JSON numbers, and what a
    user sends reaches the Engine as it came."""
    import http.client
    g = object.__new__(Gateway)
    g.cfg, g.max_body, g.slots = {}, 1 << 20, threading.BoundedSemaphore(4)
    seen: list = []

    def route(method: str, path: str, bearer: Any, body: dict) -> tuple[int, dict]:
        seen.append(body)
        return 200, {"prompts": [{"kind": "approve", "input": decimals.loads(ARGS)}]}
    g.route = route
    srv = g.server()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1])

    def post(text: str) -> tuple[int, str]:
        c.request("POST", "/v1/x", text)
        r = c.getresponse()
        return r.status, r.read().decode()
    assert post('{"answer": 0.10}') == (200, f'{{"prompts": [{{"kind": "approve", "input": {ARGS}}}]}}')
    assert seen == [{"answer": {"$number": "0.10"}}]
    assert post('{"answer": NaN}')[0] == post("0.5")[0] == 400
    stored: list = []
    g.http = type("H", (), {"post": lambda self, p, json, headers: (stored.append(json["input"]), type("R", (), {"status_code": 202}))[1]})()
    g.alias_token = lambda alias: "t"
    g.submit("session.x", {"op": "respond", **seen[0]})
    import base64
    raw = base64.b64decode(stored[0])
    assert raw == b'{"op": "respond", "answer": 0.10}' and U.json_input(raw)["answer"] == {"$number": "0.10"}
    assert U.digest({"answer": {"$number": "0.10"}}) == U.digest({"answer": {"$number": "1e-1"}}) != U.digest({"answer": 1})


# ---- one deployment -------------------------------------------------------------------------------------

def approve_scaling(doc: dict) -> None:
    doc["services"]["sessions"]["init"]["target"]["init"]["approval"] = ["mcp__scale"]


@pytest.mark.mcp("numbers")
@pytest.mark.definition(approve_scaling, {"model": "scaling"})
def test_fractions_through_a_deployment_and_a_worker_killed_during_the_call(deployment):
    """The person approves the number they are shown, the server gets that number, the model its
    answer; a call under way when every Worker is killed is uncertain and is not made again when the
    model writes the same number otherwise."""
    d = deployment
    sid = d.session(ALICE)

    def approved(n: int, shown: str) -> None:
        raw = until(lambda: (r := d.gateway_text(ALICE, f"/v1/sessions/{sid}/prompts")).count('"pending"') == 1 and r, what=f"approval {n}")
        [p] = [p for p in exact(raw)["prompts"] if p["status"] == "pending"]
        # the whole request the call sends (README §6): the tool's input under ``input``, its numbers as written
        assert (p["tool"], p["input"]["op"], p["input"]["input"]) == ("mcp__scale", "invoke", exact(shown)), raw
        assert d.respond(ALICE, sid, p["prompt"], f"a{n}", {"choice": "approve"})[0] == 202

    sent = '{"factor": 0.30000000000000004, "unit": 1.0}'
    d.post(ALICE, sid, "t1", {"text": f"scale {sent}"})
    approved(1, sent)
    text = d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    assert json.loads(text)[0]["ok"]["structured"]["scaled"] == 0.3, text
    log = d.dir / "numbers.log"
    assert exact(log.read_text())["params"]["arguments"] == exact(sent)

    (d.dir / "mcp-hold").write_text("")
    d.post(ALICE, sid, "t2", {"text": 'scale {"factor": 0.5} then {"factor": 5e-1} then {}'})
    approved(2, '{"factor": 0.5}')
    until(lambda: len(log.read_text().splitlines()) == 2, what="the call is under way")
    for name in list(d.workers):
        d.kill_worker(name)
    (d.dir / "mcp-hold").unlink()
    d.start_pools(generation=2)
    ok = d.done(ALICE, sid, "t2")["result"]["ok"]
    refused = {"refused": "uncertain_not_repeated"}
    assert json.loads(ok["text"]) == [{"uncertain": harness.UNCERTAIN_NOTE}, refused, refused], ok
    assert len(log.read_text().splitlines()) == 2


@pytest.mark.mcp("numbers")
@pytest.mark.definition(lambda doc: None, {"model": "scaling"})
@pytest.mark.oracle_history_mb(256)  # 14 turns; every step records the Agent's whole state (~20-30 KB): ~140 MB
def test_values_nested_too_deep_through_a_deployment(deployment):
    """A tool's input from the model, an answer and a schema from the MCP server, at each depth around
    the codec's limit: the turn ends saying so, or the call is told cut, and the conversation goes on.
    (The fixture checks that no commit failed and that the histories conform.)"""
    d = deployment
    sid = d.session(ALICE)
    n_turn = iter(range(1, 1000))

    def say(sid: str, text: str) -> str:
        key = f"t{next(n_turn)}"
        d.post(ALICE, sid, key, {"text": text})
        return d.done(ALICE, sid, key)["result"]["ok"]["text"]

    log = d.dir / "numbers.log"
    for n in (bounds.DEPTH - 3, *DEEP):  # the model's answer has four levels around the input
        assert say(sid, f"deep {n}") == f"the model failed: refused (result_too_deep: more than {bounds.DEPTH} levels)"
        assert not log.exists()
    assert '"scaled"' in say(sid, f"deep {bounds.DEPTH - 4}") and len(log.read_text().splitlines()) == 1

    for n in (bounds.DEPTH - 1, *DEEP):  # the answer has two
        assert "truncated" in json.loads(say(sid, f'scale {{"nested": {n}}}'))[0]["ok"]
    assert json.loads(say(sid, f'scale {{"nested": {bounds.DEPTH - 2}}}')) == [P.ok({"content": [], "structured": json.loads(lists(bounds.DEPTH - 2)), "error": False})]
    assert "uncertain" in say(sid, f'scale {{"nested": {FAR}}}')  # it ran, and what it said cannot be read
    assert '"scaled"' in say(sid, 'scale {"factor": 0.5}')

    (d.dir / "mcp-schema").write_text(" ".join(str(n) for n in (bounds.DEPTH - 4, *DEEP)))  # in one listing
    sid = d.session(ALICE)
    names, _system = json.loads(say(sid, "tools"))
    # the tools the MCP executor left out as too deep never reach the model (its listing names them in ``left_out``)
    assert [n for n in names if n.startswith("mcp__")] == [f"mcp__deep-{bounds.DEPTH - 4}", "mcp__scale"]
    assert '"scaled"' in say(sid, 'scale {"factor": 0.5}')
