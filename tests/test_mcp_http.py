"""C4: MCP over Streamable HTTP against a real server (the official SDK's MCPServer), in both
response forms (JSON and SSE). The executor names its server; the Worker's configuration says it
is reached over HTTP. A call's credential goes as a Bearer token. A call sent whose response is
lost is Uncertain, never refused (H_NR). An unknown server is Unresolvable before anything is
recorded."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from entelia.wire import Endpoint, Init
from entelia_mcp import Mcp, McpState, connect
from entelia_mcp.backend import NotSent, Uncertain, Unresolvable
from entelia_mcp.http import HttpClient
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std import runtime

HERE = Path(__file__).resolve().parent
pytest.importorskip("mcp.server.mcpserver", reason="the MCP SDK (pip install mcp) runs the test server")


def free_port() -> int:
    """A TCP port on 127.0.0.1, free now, below the kernel's ephemeral range (32768 and up on
    Linux): a port bound later, after other processes start, is then never taken by one of their
    outgoing connections."""
    import random
    import socket
    for _ in range(200):
        port = random.randrange(20000, 32000)
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("no free port below the ephemeral range")


def start(tmp_path: Path, *flags: str):
    secrets = tmp_path / "secrets.json"
    secrets.write_text(json.dumps({"mcp": "mcp-secret-" + tmp_path.name[-6:], "conn": "conn-token"}))
    port = free_port()
    proc = subprocess.Popen([sys.executable, str(HERE / "mcp_http_server.py"), str(secrets), str(port), *flags],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    url = f"http://127.0.0.1:{port}/mcp"
    for _ in range(100):
        try:
            httpx.get(url, timeout=0.5)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    return proc, url, secrets


@pytest.fixture(params=["sse", "json"])
def server(request, tmp_path):
    proc, url, secrets = start(tmp_path, *(["--json"] if request.param == "json" else []))
    yield url, secrets
    proc.kill()
    proc.wait()


def cfg(url, secrets):
    return {"mcp_servers": {"tools": {"transport": "http", "url": url}}, "resource_secrets_file": str(secrets)}


def test_tools_listed_and_called_over_http_with_the_calls_credential(server):
    url, secrets = server
    token = json.loads(secrets.read_text())["mcp"]
    client, own = connect("tools", cfg(url, secrets))
    assert isinstance(client, HttpClient) and own is None
    [listed] = client.session("tools", [{"method": "tools/list", "params": {}}], None)
    assert [t["name"] for t in listed["result"]["tools"]] == ["word_stats"]
    call = {"method": "tools/call", "params": {"name": "word_stats", "arguments": {"text": "a b c"},
                                               "_meta": {"idempotencyKey": "k-1"}}}
    [r] = client.session("tools", [call], token)
    assert r["result"]["content"][0]["text"] == "words: 3", r
    [denied] = client.session("tools", [call], "wrong")
    assert denied["error"]["message"] == "unauthorized" and "resource_metadata" in denied["error"]["www_authenticate"]
    log = [json.loads(x) for x in (secrets.parent / "mcp.log").read_text().splitlines()]
    assert [(e["tool"], e["key"]) for e in log] == [("word_stats", "k-1")]  # the denied call never ran


def test_the_program_answers_over_http(server, monkeypatch):
    url, secrets = server
    token = json.loads(secrets.read_text())["mcp"]
    from entelia_std import credentials
    monkeypatch.setattr(credentials, "resolve", lambda ref, res, cfg=None: token if ref == "cred-ok" else ("bad" if ref else None))
    runtime.configure(cfg(url, secrets))
    try:
        s, mcp = McpState(server="tools"), Mcp()
        job = lambda req: Job(Endpoint(Init(0), "+"), 1, req)  # noqa: E731
        assert [t["name"] for t in mcp.invoke(s, job({"op": "list"}))["ok"]["tools"]] == ["word_stats"]
        ok = mcp.invoke(s, job({"op": "invoke", "operation": "word_stats", "input": {"text": "x y"}, "cred": "cred-ok"}))
        assert ok == P.ok({"content": [{"type": "text", "text": "words: 2"}], "structured": {"result": "words: 2"}, "error": False})
        assert mcp.invoke(s, job({"op": "invoke", "operation": "word_stats", "input": {}, "cred": "cred-x"})) \
            == P.refused("unauthorized")
        with pytest.raises(Unresolvable):
            mcp.reachable(McpState(server="elsewhere"), job({"op": "list"}))
    finally:
        runtime.configure({})


def test_a_call_whose_response_is_lost_is_uncertain(tmp_path):
    proc, url, secrets = start(tmp_path, "--drop-after-call")
    try:
        token = json.loads(secrets.read_text())["mcp"]
        client, _ = connect("tools", cfg(url, secrets))
        with pytest.raises(Uncertain):
            client.session("tools", [{"method": "tools/call", "params": {"name": "word_stats",
                                      "arguments": {"text": "a"}, "_meta": {"idempotencyKey": "k-lost"}}}], token)
        log = [json.loads(x) for x in (secrets.parent / "mcp.log").read_text().splitlines()]
        assert [e["key"] for e in log] == ["k-lost"]  # it did run: reporting it as not run would be wrong
    finally:
        proc.kill()
        proc.wait()


def test_a_call_that_waited_for_a_session_closed_meanwhile_goes_in_a_new_one(server):
    """The first call's response is lost: its session is closed. The second was waiting for it, so nothing of
    it was sent: it is made, not ``uncertain``."""
    import threading
    import entelia_mcp.http as H
    url, secrets = server
    token = json.loads(secrets.read_text())["mcp"]
    client, _ = connect("tools", cfg(url, secrets))
    client.session("tools", [_call("k1")], token)
    [s] = [s for (u, _), s in H._POOL.items() if u == url]
    got, entered, go_on = [], threading.Event(), threading.Event()

    def lost(req):
        entered.set()
        go_on.wait(10)
        raise Uncertain("lost")
    s.request = lost

    def first():
        with pytest.raises(Uncertain):
            client.session("tools", [_call("k2")], token)
    a = threading.Thread(target=first)
    b = threading.Thread(target=lambda: got.extend(client.session("tools", [_call("k3")], token)))
    a.start()
    assert entered.wait(10)
    b.start()
    time.sleep(0.3)  # waiting for the same session
    go_on.set()
    a.join(10)
    b.join(10)
    assert got and got[0]["result"]["content"][0]["text"] == "words: 2"


@pytest.mark.parametrize("failure, why", [("store", "store_unavailable"), ("oauth", "bad_credential")])
def test_a_credential_that_cannot_be_had_is_refused_before_anything_is_sent(monkeypatch, failure, why):
    from entelia_std import credentials, oauth
    def resolve(*a):
        raise credentials.StoreUnavailable("down") if failure == "store" else oauth.OAuthError("no client secret here")
    monkeypatch.setattr(credentials, "resolve", resolve)
    runtime.configure({"mcp_servers": {"tools": {"transport": "http", "url": f"http://127.0.0.1:{free_port()}/mcp"}}})
    try:
        job = Job(Endpoint(Init(0), "+"), 1, {"op": "invoke", "operation": "x", "input": {}, "cred": "c"})
        assert Mcp().invoke(McpState(server="tools"), job) == P.refused(why)
    finally:
        runtime.configure({})


def test_an_unreachable_server_is_not_sent_and_refused_unavailable(tmp_path, monkeypatch):
    """mcp.md §5: nothing reached the server, so ``refused(unavailable)``; never the name of a tool's own failure."""
    from entelia_std import credentials
    conf = {"mcp_servers": {"tools": {"transport": "http", "url": f"http://127.0.0.1:{free_port()}/mcp"}}}
    client, _ = connect("tools", conf)
    with pytest.raises(NotSent, match="cannot connect"):
        client.session("tools", [{"method": "tools/list", "params": {}}], None)
    monkeypatch.setattr(credentials, "resolve", lambda *a, **k: "s")
    runtime.configure(conf)
    try:
        job = lambda req: Job(Endpoint(Init(0), "+"), 1, req)  # noqa: E731
        for req in ({"op": "list"}, {"op": "invoke", "operation": "x", "input": {}, "cred": "c"}):
            assert Mcp().invoke(McpState(server="tools"), job(req)) == P.refused("unavailable")
    finally:
        runtime.configure({})


def test_unknown_servers_and_transports_are_unresolvable(tmp_path):
    with pytest.raises(Unresolvable):
        connect("tools", {})
    with pytest.raises(Unresolvable):
        connect("tools", {"mcp_servers": {"tools": {"transport": "carrier-pigeon"}}})
    with pytest.raises(Unresolvable):  # a connection secret this Worker cannot resolve
        connect("tools", {"mcp_servers": {"tools": {"transport": "http", "url": "http://x/mcp", "secret": "nope"}},
                          "resource_secrets_file": str(tmp_path / "none.json")} if (tmp_path / "none.json").write_text("{}") else {})



def _call(key, text="a b"):
    return {"method": "tools/call", "params": {"name": "word_stats", "arguments": {"text": text},
                                               "_meta": {"idempotencyKey": key}}}


def test_a_session_is_kept_per_credential_and_reopened_when_the_server_forgets_it(tmp_path):
    """C4 persistent sessions: calls with one credential share one MCP session; another credential
    never rides on it; a server restarted (its sessions gone: 404) is met by a new session, the
    call sent once; an idle session is closed and a new one opened."""
    import entelia_mcp.http as H
    proc, url, secrets = start(tmp_path)
    port = url.split(":")[2].split("/")[0]
    token = json.loads(secrets.read_text())["mcp"]
    client, _ = connect("tools", {**cfg(url, secrets), "mcp_session_idle_s": 2})
    log = lambda: [json.loads(x) for x in (secrets.parent / "mcp.log").read_text().splitlines()]  # noqa: E731
    try:
        for k in ("k1", "k2", "k3"):
            [r] = client.session("tools", [_call(k)], token)
            assert r["result"]["content"][0]["text"] == "words: 2", r
        assert len({e["session"] for e in log()}) == 1 and log()[0]["session"]
        [denied] = client.session("tools", [_call("k4")], "another-principals-token")
        assert denied["error"]["message"] == "unauthorized"  # its own session, refused at the server
        assert sum(k[0] == url for k in H._POOL) == 2
        proc.kill()
        proc.wait()
        proc = subprocess.Popen([sys.executable, str(HERE / "mcp_http_server.py"), str(secrets), port],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(100):
            try:
                httpx.get(url, timeout=0.5)
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        [r] = client.session("tools", [_call("k5")], token)  # 404 for the old session: a new one
        assert r["result"]["content"][0]["text"] == "words: 2", r
        assert [e["key"] for e in log()] == ["k1", "k2", "k3", "k5"]  # k5 ran once
        assert log()[-1]["session"] != log()[0]["session"]
        time.sleep(2.5)
        client.session("tools", [_call("k6")], token)
        assert log()[-1]["session"] != log()[-2]["session"]  # the idle one was closed
    finally:
        H._close_all()
        proc.kill()
        proc.wait()


def test_a_stdio_server_process_is_kept_per_credential(tmp_path):
    import entelia_mcp.client as C
    from entelia_mcp.client import StdioClient
    secrets = tmp_path / "secrets.json"
    secrets.write_text(json.dumps({"mcp": "stdio-secret"}))
    c = StdioClient({"mcp_servers": {"tools": {"command": [sys.executable, str(HERE / "mcp_server.py"), str(secrets)]}}})
    log = lambda: [json.loads(x) for x in (tmp_path / "mcp.log").read_text().splitlines()]  # noqa: E731
    try:
        for k in ("k1", "k2"):
            [r] = c.session("tools", [_call(k)], "stdio-secret")
            assert r["result"]["content"][0]["text"] == "words: 2", r
        assert len({e["pid"] for e in log()}) == 1
        [other] = c.session("tools", [_call("k3")], "wrong")
        assert other["result"].get("isError")  # its own process, with its own (wrong) token
        [p] = [p for k, p in C._POOL.items() if k[0] == "tools" and p.proc.poll() is None and
               k[1] == __import__("hashlib").sha256(b"stdio-secret").hexdigest()]
        p.proc.kill()
        p.proc.wait()
        [r] = c.session("tools", [_call("k4")], "stdio-secret")  # it ended between calls: a new one
        assert r["result"]["content"][0]["text"] == "words: 2", r
        assert [e["key"] for e in log()] == ["k1", "k2", "k4"] and log()[-1]["pid"] != log()[0]["pid"]
    finally:
        C._end_all()


def test_a_stdio_answer_written_together_with_a_notification_is_read(tmp_path):
    """F.3 audit: a server that writes a notification and its answer in one write. Both lines are
    in the reader's buffer at once; the answer is read at once, not lost at the deadline. A line
    that never ends (no newline) does not hold the call past its deadline."""
    import time

    import entelia_mcp.client as C
    script = tmp_path / "server.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if m.get('method') == 'stall':\n"
        "        sys.stdout.write('{\"partial\": '); sys.stdout.flush(); continue\n"
        "    note = json.dumps({'jsonrpc': '2.0', 'method': 'notifications/message', 'params': {}})\n"
        "    sys.stdout.write(note + '\\n' + json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'ok': m['method']}}) + '\\n')\n"
        "    sys.stdout.flush()\n")
    proc = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True)
    c = C.StdioClient({})
    try:
        t = time.monotonic()
        for i in range(1, 4):
            assert c._call(proc, i, f"m{i}", {}, time.monotonic() + 5)["result"] == {"ok": f"m{i}"}
        assert time.monotonic() - t < 2
        t = time.monotonic()
        assert c._call(proc, 9, "stall", {}, time.monotonic() + 0.5)["error"]["message"] == "no response"
        assert time.monotonic() - t < 1.5
    finally:
        proc.kill()
        proc.wait()


# ---- requests from the server inside a response stream (mcp.md §II.9 change 4) -----------------------------------


def asking_server(method: str):
    """A Streamable HTTP server whose ``tools/call`` answers in an SSE stream: first a request of its own (``method``,
    with the call's own id), then, only once the client has POSTed its response to that, the call's result, whose text
    is that response. A client that read the whole stream before answering would never get it."""
    import http.server
    import queue
    import threading
    responses: queue.Queue = queue.Queue()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            m = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "method" not in m:                       # the client's response to the server's request
                responses.put(m)
                return self.reply(202, b"")
            if m["method"] == "initialize":
                body = {"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                                                                   "serverInfo": {"name": "asking", "version": "0"}}}
                return self.reply(200, json.dumps(body).encode(), {"Mcp-Session-Id": "s-1"})
            if "id" not in m:
                return self.reply(202, b"")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.event({"jsonrpc": "2.0", "id": m["id"], "method": method, "params": {}})
            try:
                got = responses.get(timeout=5)
            except queue.Empty:
                return                                  # never answered: the stream ends with no result
            self.event({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [{"type": "text", "text": json.dumps(got)}]}})

        def event(self, m: dict) -> None:
            self.wfile.write(b"data: " + json.dumps(m).encode() + b"\n\n")
            self.wfile.flush()

        def reply(self, status: int, body: bytes, headers: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/mcp"


def test_a_server_ping_during_a_call_is_answered_and_the_call_completes():
    import entelia_mcp.http as H
    server, url = asking_server("ping")
    try:
        [r] = HttpClient({"mcp_timeout_s": 10}, {"url": url}).session("tools", [_call("k1")], None)
    finally:
        H._close_all()
        server.shutdown()
    got = json.loads(r["result"]["content"][0]["text"])
    assert set(got) == {"jsonrpc", "id", "result"} and got["result"] == {} and got["id"] == r["id"]


def test_a_sampling_request_from_the_server_is_refused_with_method_not_found():
    import entelia_mcp.http as H
    server, url = asking_server("sampling/createMessage")
    try:
        [r] = HttpClient({"mcp_timeout_s": 10}, {"url": url}).session("tools", [_call("k1")], None)
    finally:
        H._close_all()
        server.shutdown()
    got = json.loads(r["result"]["content"][0]["text"])
    assert got["error"]["code"] == -32601 and "result" not in got
