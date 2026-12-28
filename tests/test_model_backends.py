"""Backends selected by executors, connected by Workers (sel-target.md §6.0, the Model reference;
gate items 29, 30, 36, 38): one Model Worker serves executors on different inference services;
the generic provider makes Model executors within its policy; an Agent gets its own Model from a
provider; a target the Worker cannot resolve is never served by another backend."""

from __future__ import annotations

import json

import pytest
from entelia_model import targets
from entelia_model.chat_completions import ChatCompletions
from fixtures import fake_inference

ALICE = "tok-alice"
REQ = {"op": "infer", "messages": [{"role": "user", "text": "hello"}]}


def models(d) -> dict:
    return {e: x for e, t, x, _ in d.states() if t == "std.model"}


# ---- the package's own resolution -------------------------------------------------------------


def test_a_target_is_resolved_by_the_worker_or_refused_never_replaced(tmp_path):
    secrets = tmp_path / "secrets.json"
    secrets.write_text(json.dumps({"k": "s3cret"}))
    cfg = {"model_services": {"a": {"endpoint": "http://a.internal/v1", "secret": "k"}},
           "model_endpoints": ["https://allowed.example/"], "resource_secrets_file": str(secrets)}
    assert targets.connection({"driver": "openai-compatible", "service": "a"}, cfg) == \
        {"endpoint": "http://a.internal/v1", "secret": "s3cret", "ambient": False}
    assert targets.connection({"driver": "openai-compatible", "endpoint": "https://allowed.example/v1"}, cfg)["endpoint"]
    for target, why in [({"driver": "nope"}, "no model driver"),
                        ({"driver": "openai-compatible", "service": "b"}, "no model service"),
                        ({"driver": "openai-compatible", "endpoint": "http://10.0.0.1/v1"}, "may not reach"),
                        ({"driver": "openai-compatible", "service": "a", "endpoint": "https://allowed.example/"},
                         "not both")]:
        with pytest.raises(targets.Unresolvable, match=why):
            targets.resolve(target, cfg)


def test_allowed_endpoints_match_whole_hosts_and_path_segments():
    allow = ["https://allowed.example/v1", "http://10.0.0.5:8000/"]
    assert targets.allowed("https://allowed.example/v1", allow)
    assert targets.allowed("https://allowed.example/v1/chat", allow)
    assert targets.allowed("http://10.0.0.5:8000/v1", allow)
    for url in ["https://allowed.example.evil/v1", "https://allowed.example/v10", "https://allowed.example/v1/../x",
                "http://allowed.example/v1", "https://allowed.example:444/v1", "https://u@allowed.example/v1",
                "http://10.0.0.5:8001/v1", "http://10.0.0.5/v1", "https://allowed.example/v1?x=1"]:
        assert not targets.allowed(url, allow), url


def test_a_target_has_exactly_one_form():
    from entelia import initialization
    ok = [{"driver": "d"}, {"driver": "d", "service": "s"}, {"driver": "d", "endpoint": "https://e/v1"}]
    bad = [{"driver": "d", "service": "s", "endpoint": "https://e/v1"}, {"service": "s"}, {"driver": "d", "x": 1}]
    for t in ok:
        initialization.check(targets.TARGET_SCHEMA, t)
    for t in bad:
        with pytest.raises(initialization.InitError):
            initialization.check(targets.TARGET_SCHEMA, t)


def test_credentials_only_as_the_connection_names_them():
    from entelia_model.claude import ClaudeBackend
    with pytest.raises(targets.Unresolvable, match="secret"):
        ClaudeBackend({}, {"endpoint": "https://allowed.example/v1", "secret": None, "ambient": False}).client()


def test_a_malformed_response_is_unreadable_never_repaired():
    import http.server
    import threading

    class Bad(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
                {"id": "c1", "function": {"name": "t", "arguments": "{not json"}}]}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Bad)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(targets.Unreadable):
            ChatCompletions({}, {"endpoint": f"http://127.0.0.1:{server.server_port}/v1", "secret": None}).infer(
                "m", {"messages": [{"role": "user", "text": "hi"}], "tools": [], "options": {}})
    finally:
        server.shutdown()


def test_the_chat_completions_adapter_speaks_the_inference_contract():
    server, url, seen = fake_inference.serve("x")
    try:
        out = ChatCompletions({}, {"endpoint": url, "secret": "t"}).infer(
            "m1", {"system": "be brief", "messages": [{"role": "user", "text": "hi"}], "tools": [],
                   "options": {"maxTokens": 10}})
    finally:
        server.shutdown()
    assert out == {"text": "x/m1: hi", "calls": [], "stop": "end", "usage": None, "model": None}
    [r] = seen
    assert r["path"] == "/v1/chat/completions" and r["auth"] == "Bearer t"
    assert r["body"]["max_tokens"] == 10 and r["body"]["messages"][0] == {"role": "system", "content": "be brief"}


# ---- one Worker, several backends; no fallback (gate 29, 38) ----------------------------------


def test_one_model_worker_serves_executors_on_different_backends(deployment):
    d = deployment
    for name, service, model in [("model-a", "inference-a", "qwen"), ("model-b", "inference-b", "llama"),
                                 ("model-x", "nowhere", "qwen")]:
        init = {"target": {"driver": "openai-compatible", "service": service}, "model": model}
        assert "ok" in d.admin(f"create:{name}", "root", {"op": "create", "name": name, "type": "std.model",
                                                          "init": init})
        assert "ok" in d.admin(name, "root", {"op": "lookup", "name": name})
    assert d.admin("infer:a", "model-a", REQ)["ok"]["text"] == "inference-a/qwen: hello"
    assert d.admin("infer:b", "model-b", REQ)["ok"]["text"] == "inference-b/llama: hello"
    assert [r["auth"] for r in d.inference["inference-b"]] == ["Bearer b-token"]  # the Worker's secret
    assert [r["auth"] for r in d.inference["inference-a"]] == [None]
    states = models(d)
    assert "b-token" not in json.dumps(states)  # never in committed state

    # the Model Worker replaced: the same executors, their selected targets unchanged, still served
    before = {e: x["target"] for e, x in models(d).items()}
    d.kill_worker("agents-1")
    d.start_worker("agents-2", "agents")
    assert d.admin("infer:b2", "model-b", REQ)["ok"]["text"] == "inference-b/llama: hello"
    assert {e: x["target"] for e, x in models(d).items()} == before
    assert [r["auth"] for r in d.inference["inference-b"]] == ["Bearer b-token"] * 2

    # a target this Worker cannot resolve: no answer, nothing recorded, no other backend used
    with pytest.raises(AssertionError, match="timed out"):
        d.admin("infer:x", "model-x", REQ, timeout=5)
    [x] = [s for s in models(d).values() if s["target"].get("service") == "nowhere"]
    assert x["record"] == []
    assert len(d.inference["inference-a"]) == 1 and len(d.inference["inference-b"]) == 2
    logs = "".join(p.read_text(errors="replace") for p in d.logs)
    assert "this Worker has no model service 'nowhere'" in logs


# ---- the generic provider makes Model executors within its policy (gate 36) -------------------


def test_the_provider_allows_only_the_policys_backend_and_model_pairs(deployment):
    d = deployment
    pol = {"std.model": {
        "init": {},
        "overrides": {"target": {"type": "object"}, "model": {"type": "string"}},
        "all": {"oneOf": [
            {"properties": {"target": {"properties": {"service": {"const": "inference-a"}}, "required": ["service"]},
                            "model": {"enum": ["qwen", "llama"]}}, "required": ["target", "model"]},
            {"properties": {"target": {"properties": {"service": {"const": "inference-b"}}, "required": ["service"]},
                            "model": {"const": "big"}}, "required": ["target", "model"]}]}}}
    assert "ok" in d.admin("models", "root", {"op": "create", "name": "models", "type": "std.provider",
                                              "init": {"policies": pol}})
    assert "ok" in d.admin("models:end", "root", {"op": "lookup", "name": "models"})

    def prov(key: str, service: str, model: str) -> dict:
        return d.admin(key, "models:end", {"op": "prov", "type": "std.model", "def": {
            "target": {"driver": "openai-compatible", "service": service}, "model": model}})

    # a def the policy's ``all`` refuses is ``bad_def`` naming it; ``not_allowed`` is only for the type (provider.md §6)
    assert prov("p:bad-pair", "inference-b", "qwen") == {"refused": "bad_def: all"}
    assert prov("p:bad-host", "inference-a", "big") == {"refused": "bad_def: all"}
    assert d.admin("p:secret", "models:end", {"op": "prov", "type": "std.model", "def": {
        "target": {"driver": "openai-compatible", "service": "inference-a", "secret": "x"}, "model": "qwen"}}) \
        == {"refused": "bad_def: target"}  # a field the type's own schema does not have
    assert "ep" in prov("p:b", "inference-b", "big")["ok"]
    assert d.admin("infer:p", "p:b", REQ)["ok"]["text"] == "inference-b/big: hello"


# ---- an Agent gets its own Model from a provider (gate 30) ------------------------------------


def provisioned_models(doc: dict) -> None:
    """The operator's definition: a Model provider granted to sessions, no shared Model; each session provisions its
    own Model, which its Agents look up as ``model`` (agent.md I.2.2: ``model`` comes at creation or by a named
    ``lookup``; a session's ``provisioned`` service is an entry of its Registry, session.md §4.1)."""
    doc["services"]["models"] = {"type": "std.provider", "init": {"policies": {"std.model": {
        "init": {"target": {"driver": "scripted"}},
        "overrides": {"model": {"type": "string", "enum": ["echo"]}}}}}}
    sessions = doc["services"]["sessions"]["init"]
    sessions["grants"]["models"] = "$grant:models"
    sessions["services"] = [s for s in sessions["services"] if s["name"] != "model"]
    sessions["services"].append({"name": "model", "kind": "provisioned", "grant": "models",
                                 "call": {"op": "prov", "type": "std.model", "def": {"model": "echo"}}})


@pytest.mark.definition(provisioned_models, {})
def test_an_agent_provisions_its_own_model(deployment):
    d = deployment
    sid = d.session(ALICE)
    assert d.post(ALICE, sid, "c1", {"op": "open"})[0] == 202
    d.done(ALICE, sid, "c1")
    status, body = d.post(ALICE, sid, "t1",  # a turn: the Agent stays
                          {"op": "message", "conversation": "c1", "text": "say this back"})
    assert status == 202, body
    # echoed: the provisioned scripted Model answered (Root's ``summarize`` would say "no file named")
    assert "say this back" in d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    assert [s["model"] for s in models(d).values() if s["model"] == "echo"] == ["echo"]  # one, the session's own


def test_streamed_tool_calls_repeated_or_sharing_an_index_are_assembled_or_refused():
    """Provider deviations seen with gpt-oss over OpenRouter: the complete arguments sent again in a
    later chunk (the same object twice: one call); a second call at the same index with its own id
    (a new call). Two different objects under one id are not guessed at."""
    import json as J
    from entelia_model.chat_completions import ChatCompletions

    def sse(*deltas, finish="tool_calls"):
        lines = [f"data: {J.dumps({'choices': [{'delta': {'tool_calls': d}}]})}" for d in deltas]
        return lines + [f"data: {J.dumps({'choices': [{'delta': {}, 'finish_reason': finish}]})}", "data: [DONE]"]

    args = '{"path": "/a"}'
    got = ChatCompletions._assembled(sse([{"index": 0, "id": "c1", "function": {"name": "read", "arguments": args[:5]}}],
                                         [{"index": 0, "function": {"arguments": args[5:]}}],
                                         [{"index": 0, "function": {"arguments": args}}]), lambda _: None)
    [call] = got["choices"][0]["message"]["tool_calls"]
    assert J.loads(call["function"]["arguments"]) == {"path": "/a"}
    got = ChatCompletions._assembled(sse([{"index": 0, "id": "c1", "function": {"name": "read", "arguments": args}}],
                                         [{"index": 0, "id": "c2", "function": {"name": "read", "arguments": '{"path": "/b"}'}}]),
                                     lambda _: None)
    assert [(c["id"], J.loads(c["function"]["arguments"])) for c in got["choices"][0]["message"]["tool_calls"]] == \
        [("c1", {"path": "/a"}), ("c2", {"path": "/b"})]
    got = ChatCompletions._assembled(sse([{"index": 0, "id": "c1", "function": {"name": "read", "arguments": args + '{"path": "/b"}'}}]),
                                     lambda _: None)
    with pytest.raises(ValueError):
        J.loads(got["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])


def test_a_stream_cut_off_before_its_end_is_no_answer():
    said = 'data: {"choices": [{"delta": {"content": "half an ans"}}]}'
    with pytest.raises(targets.Lost):
        ChatCompletions._assembled([said], lambda _: None)
    assert ChatCompletions._assembled([said, "data: [DONE]"], lambda _: None)["choices"][0]["message"]["content"] == "half an ans"


def test_the_claude_client_sends_a_request_once():
    """What is sent again is the Tool's decision, recorded in its ledger: an effect of a nonrepeatable service is not repeated."""
    from entelia_model.claude import ClaudeBackend
    pytest.importorskip("anthropic")
    assert ClaudeBackend({}, {"secret": "x"}).client().max_retries == 0


def test_gpt_oss_quirks_seen_on_the_reference_deployment_are_read_and_nothing_else():
    """A replayed request on the reference deployment: gpt-oss (several providers) closes an
    object once too often (``{"data": "…"}}``) and leaks a format token into a name
    (``docs__text<|channel|>commentary``). Both are unambiguous and read; other damage is refused."""
    from entelia_model.chat_completions import _arguments, _name
    assert _arguments('{"data": "x"}}') == {"data": "x"} and _arguments('{"a": [1]}]} \n') == {"a": [1]}
    assert _name("docs__text<|channel|>commentary") == "docs__text" and _name("docs__text") == "docs__text"
    for bad in ('{"a": 1}{"b": 2}', '{"a": 1} x', '{"a": '):
        with pytest.raises(ValueError):
            _arguments(bad)



def test_a_backends_failures_say_whether_anything_was_sent_and_whether_it_did_anything():
    """model.md §II.6: ``NotSent`` when no connection was made; ``Rejected(kind)`` for a status the service answers
    without acting (429 ``rate_limited``, 401/403 ``unauthorized``, 404 ``unknown_model``, a context too long, any other
    4xx ``rejected {status}``); ``Lost`` when it was sent and no answer came (a timeout, 5xx, 529). The Claude SDK's own
    exception types are told apart the same way. Which of them are retried, and how long, is the executor's."""
    import socket
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from entelia_model.claude import ClaudeBackend
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    closed = s.getsockname()[1]
    s.close()
    req = {"system": "", "messages": [{"role": "user", "text": "hi"}], "tools": []}
    with pytest.raises(targets.NotSent):
        ChatCompletions({}, {"endpoint": f"http://127.0.0.1:{closed}/v1"}).infer("m", req)

    def status(code, body=b""):
        class Answer(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        return Answer

    class Silent(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            import time
            time.sleep(3)

        def log_message(self, *a):
            pass
    for handler, raised, kind in ((status(503), targets.Lost, None), (status(429), targets.Rejected, "rate_limited"),
                                  (status(401), targets.Rejected, "unauthorized"), (status(404), targets.Rejected, "unknown_model"),
                                  (status(400, b'{"error": {"message": "maximum context length is 8192 tokens"}}'),
                                   targets.Rejected, "too_long"),
                                  (status(400), targets.Rejected, "rejected"), (Silent, targets.Lost, None)):
        srv = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            backend = ChatCompletions({"model_timeout_s": 1}, {"endpoint": f"http://127.0.0.1:{srv.server_port}/v1"})
            with pytest.raises(raised) as got:
                backend.infer("m", req)
            assert kind is None or got.value.kind == kind
            assert kind != "rejected" or got.value.detail == {"status": 400}
        finally:
            srv.shutdown()

    import anthropic
    import httpx

    class Client:
        def __init__(self, exc):
            def post(*a, **kw):
                raise exc
            self.post = post
    request = httpx.Request("POST", "https://api.example/v1/messages")
    refused = anthropic.APIConnectionError(request=request)
    refused.__cause__ = httpx.ConnectError("refused")
    for exc, raised in ((anthropic.APIConnectionError(request=request), targets.Lost), (refused, targets.NotSent),
                        (anthropic.APITimeoutError(request=request), targets.Lost),
                        (anthropic.InternalServerError("x", response=httpx.Response(529, request=request), body=None),
                         targets.Lost),
                        (anthropic.RateLimitError("x", response=httpx.Response(429, request=request), body=None),
                         targets.Rejected),
                        (anthropic.BadRequestError("x", response=httpx.Response(400, request=request), body=None),
                         targets.Rejected)):
        with pytest.raises(raised):
            ClaudeBackend({}, {"secret": "x"}, client=Client(exc)).infer("m", req)
    with pytest.raises(targets.Rejected, match="unsupported") as got:
        ClaudeBackend({}, {"secret": "x"}, client=Client(None)).infer("m", {**req, "options": {"temperature": 1}})
    assert got.value.detail == {"what": "temperature"}


def test_a_chat_completions_answer_names_its_model_and_usage():
    import http.server
    import threading

    class Counted(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({"model": "served-model", "usage": {"prompt_tokens": 5, "completion_tokens": 2,
                                                                  "prompt_tokens_details": {"cached_tokens": 1}},
                               "choices": [{"finish_reason": "stop", "message": {"content": "hi"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Counted)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        out = ChatCompletions({}, {"endpoint": f"http://127.0.0.1:{server.server_port}/v1"}).infer(
            "m", {"messages": [{"role": "user", "parts": [{"type": "text", "text": "h"}, {"type": "text", "text": "i"}]}],
                  "tools": [], "options": {}})
        with pytest.raises(targets.Rejected, match="unsupported") as got:
            ChatCompletions({}, {"endpoint": f"http://127.0.0.1:{server.server_port}/v1"}).infer(
                "m", {"messages": [{"role": "user", "parts": [{"type": "image"}]}], "tools": [], "options": {}})
        assert got.value.detail == {"what": "image"}
    finally:
        server.shutdown()
    assert out["model"] == "served-model" and out["usage"] == {"input_tokens": 5, "output_tokens": 2, "cache_read_tokens": 1}
    usage = 'data: {"model": "s", "choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}'
    got = ChatCompletions._assembled(['data: {"choices": [{"delta": {"content": "x"}, "finish_reason": "stop"}]}', usage,
                                      "data: [DONE]"], lambda _: None)
    assert got["usage"] == {"prompt_tokens": 1, "completion_tokens": 1} and got["model"] == "s"


# ---- content carried without loss (model.md §4.1, §II.9 change 4) ----------------------------------------------


class Claude:
    """A stand-in for the Messages API: answers ``response`` and keeps each request body."""

    def __init__(self, response):
        self.response, self.requests = response, []

    def post(self, path, content, cast_to, options):
        self.requests.append(json.loads(content))
        return json.dumps(self.response)


def chat_server(message: dict, finish: str = "stop"):
    """An OpenAI-compatible service answering ``message``; the request bodies it got."""
    import http.server
    import threading
    seen: list = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            body = json.dumps({"choices": [{"finish_reason": finish, "message": message}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, ChatCompletions({}, {"endpoint": f"http://127.0.0.1:{server.server_port}/v1"}), seen


END = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}
THINKING = {"type": "thinking", "thinking": "let me see", "signature": "sig-1"}
REDACTED = {"type": "redacted_thinking", "data": "opaque-bytes"}


def asking(*messages) -> dict:
    return {"system": "", "messages": [{"role": "user", "text": "hi"}, *messages], "tools": [], "options": {}}


def test_assistant_parts_reach_each_backend_in_order():
    from entelia_model.claude import ClaudeBackend
    from entelia_model.protocol import message_error
    c1, c2 = {"id": "c1", "name": "a", "input": {"x": 1}}, {"id": "c2", "name": "b", "input": {}}
    parts = [{"type": "opaque", "data": {"anthropic": THINKING}}, {"type": "text", "text": "first"},
             {"type": "call", **c1}, {"type": "text", "text": "then"}, {"type": "call", **c2}]
    message = {"role": "assistant", "parts": parts}
    assert message_error(message, ["text"]) is None
    assert message_error({"role": "assistant", "parts": parts, "text": "x"}, ["text"]) == "bad_message"
    assert message_error({"role": "assistant", "parts": [{"type": "opaque", "data": "x"}]}, ["text"]) == "bad_message"
    fake = Claude(END)
    ClaudeBackend({}, client=fake).infer("m", asking(message))
    assert fake.requests[0]["messages"][1] == {"role": "assistant", "content": [
        THINKING, {"type": "text", "text": "first"}, {"type": "tool_use", **c1}, {"type": "text", "text": "then"},
        {"type": "tool_use", **c2}]}
    server, chat, seen = chat_server({"content": "ok"})
    try:
        plain = [{"type": "text", "text": "first"}, {"type": "text", "text": "second"}, {"type": "call", **c1},
                 {"type": "call", **c2}]
        chat.infer("m", asking({"role": "assistant", "parts": plain}))
        with pytest.raises(targets.Rejected, match="unsupported") as got:
            chat.infer("m", asking(message))           # an order this protocol cannot say: refused, nothing sent
        assert got.value.refusal == {"refused": {"why": "unsupported", "what": "text after a call"}}
    finally:
        server.shutdown()
    [body] = seen
    sent = body["messages"][1]
    assert sent["content"] == [{"type": "text", "text": "first"}, {"type": "text", "text": "second"}]
    assert [(c["id"], json.loads(c["function"]["arguments"])) for c in sent["tool_calls"]] == [("c1", {"x": 1}), ("c2", {})]


def test_a_non_object_tool_input_is_unreadable():
    from entelia_model.claude import ClaudeBackend
    fake = Claude({"stop_reason": "tool_use", "content": [{"type": "tool_use", "id": "t", "name": "x", "input": "[1]"}]})
    with pytest.raises(targets.Unreadable, match="not an object"):
        ClaudeBackend({}, client=fake).infer("m", asking())


def test_thinking_blocks_come_back_as_opaque_parts_and_are_sent_back():
    from entelia_model.claude import ClaudeBackend
    from entelia_model.protocol import readable
    call = {"type": "tool_use", "id": "t1", "name": "x", "input": {"q": "y"}}
    fake = Claude({"stop_reason": "tool_use", "content": [THINKING, REDACTED, {"type": "text", "text": "looking"}, call]})
    backend = ClaudeBackend({}, client=fake)
    out = backend.infer("m", asking())
    assert out["parts"][:2] == [{"type": "opaque", "data": {"anthropic": THINKING}},
                                {"type": "opaque", "data": {"anthropic": REDACTED}}]
    assert out["text"] == "looking" and out["calls"] == [{"id": "t1", "name": "x", "input": {"q": "y"}}]
    assert readable(out) == out                         # the contract carries them
    backend.infer("m", asking({"role": "assistant", "parts": out["parts"]},
                              {"role": "tool", "id": "t1", "content": "found"}))
    assert fake.requests[1]["messages"][1]["content"] == [THINKING, REDACTED, {"type": "text", "text": "looking"}, call]


def test_an_opaque_part_of_another_driver_is_dropped_and_counted():
    from entelia_model.claude import ClaudeBackend
    theirs = {"role": "assistant", "parts": [{"type": "opaque", "data": {"elsewhere": {"r": 1}}}, {"type": "text", "text": "a"}]}
    fake = Claude(END)
    out = ClaudeBackend({}, client=fake).infer("m", asking(theirs))
    assert out["opaque_dropped"] == 1 and fake.requests[0]["messages"][1]["content"] == [{"type": "text", "text": "a"}]
    server, chat, seen = chat_server({"content": "ok"})
    try:
        got = chat.infer("m", asking({"role": "assistant", "parts": [{"type": "opaque", "data": {"anthropic": THINKING}},
                                                                     {"type": "text", "text": "a"}]}))
    finally:
        server.shutdown()
    assert got["opaque_dropped"] == 1 and seen[0]["messages"][1] == {"role": "assistant", "content": "a"}
    mine = ClaudeBackend({}, client=Claude(END)).infer("m", asking({"role": "assistant", "parts": [
        {"type": "opaque", "data": {"anthropic": THINKING}}]}))
    assert "opaque_dropped" not in mine


def test_unknown_response_blocks_are_named_in_omitted():
    from entelia_model.claude import ClaudeBackend
    from entelia_model.protocol import readable
    fake = Claude({"stop_reason": "end_turn", "content": [{"type": "text", "text": "a"},
                                                         {"type": "server_tool_use", "id": "s", "name": "web", "input": {}},
                                                         {"type": "text", "text": "b"}]})
    out = ClaudeBackend({}, client=fake).infer("m", asking())
    assert out["omitted"] == [{"index": 1, "type": "server_tool_use"}] and out["text"] == "ab"
    assert readable(out) == out
    with pytest.raises(ValueError, match="omitted"):
        readable({**out, "omitted": [{"index": -1, "type": "x"}]})


def test_a_tool_error_reaches_a_backend_without_an_error_flag():
    from entelia_model.claude import ClaudeBackend
    failed = {"role": "tool", "id": "c1", "content": {"code": 3}, "error": True}
    server, chat, seen = chat_server({"content": "ok"})
    try:
        chat.infer("m", asking({"role": "assistant", "calls": [{"id": "c1", "name": "a", "input": {}}]}, failed))
    finally:
        server.shutdown()
    tool = seen[0]["messages"][2]
    assert tool["role"] == "tool" and json.loads(tool["content"]) == {"error": True, "content": {"code": 3}}
    fake = Claude(END)
    ClaudeBackend({}, client=fake).infer("m", asking({"role": "assistant", "calls": [{"id": "c1", "name": "a", "input": {}}]},
                                                     failed))
    assert fake.requests[0]["messages"][2]["content"][0]["is_error"] is True     # its own flag where it has one


def test_user_parts_keep_their_boundaries():
    from entelia_model.claude import ClaudeBackend
    req = {"system": "", "messages": [{"role": "user", "parts": [{"type": "text", "text": "h"}, {"type": "text", "text": "i"}]}],
           "tools": [], "options": {}}
    server, chat, seen = chat_server({"content": "ok"})
    try:
        chat.infer("m", req)
    finally:
        server.shutdown()
    assert seen[0]["messages"][0] == {"role": "user", "content": [{"type": "text", "text": "h"}, {"type": "text", "text": "i"}]}
    fake = Claude(END)
    ClaudeBackend({}, client=fake).infer("m", req)
    assert fake.requests[0]["messages"][0]["content"] == [{"type": "text", "text": "h"}, {"type": "text", "text": "i"}]


def test_a_chat_completions_refusal_is_stop_refusal():
    server, chat, _ = chat_server({"content": None, "refusal": "I cannot help with that."})
    try:
        out = chat.infer("m", asking())
    finally:
        server.shutdown()
    assert out["stop"] == "refusal" and out["text"] == "I cannot help with that." and out["calls"] == []
    got = ChatCompletions._assembled(['data: {"choices": [{"delta": {"refusal": "No."}, "finish_reason": "stop"}]}',
                                      "data: [DONE]"], lambda _: None)
    assert got["choices"][0]["message"]["refusal"] == "No."
