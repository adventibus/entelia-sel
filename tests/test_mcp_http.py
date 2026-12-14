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
from entelia_mcp import Mcp, McpState, connect
from entelia_mcp.backend import Uncertain, Unresolvable
from entelia_mcp.http import HttpClient
from entelia_std import protocol as P
from entelia_std import runtime

HERE = Path(__file__).resolve().parent
pytest.importorskip("mcp.server.mcpserver", reason="the MCP SDK (pip install mcp) runs the test server")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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
    assert log == [{"tool": "word_stats", "transport": "http", "key": "k-1"}]  # the denied call never ran


def test_the_program_answers_over_http(server, monkeypatch):
    url, secrets = server
    token = json.loads(secrets.read_text())["mcp"]
    from entelia_std import credentials
    monkeypatch.setattr(credentials, "resolve", lambda ref, res: token if ref == "cred-ok" else ("bad" if ref else None))
    runtime.configure(cfg(url, secrets))
    try:
        s, mcp = McpState(server="tools"), Mcp()
        job = lambda req: {"via": {"chan": {"init": 0}, "sign": "+"}, "key": 1, "req": req}  # noqa: E731
        assert [t["name"] for t in mcp.invoke(s, job({"op": "list"}))["ok"]["tools"]] == ["word_stats"]
        ok = mcp.invoke(s, job({"op": "invoke", "operation": "word_stats", "input": {"text": "x y"}, "cred": "cred-ok"}))
        assert ok == P.ok({"content": ["words: 2"]})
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


def test_an_unreachable_server_is_an_error_answer_nothing_sent(tmp_path):
    client, _ = connect("tools", {"mcp_servers": {"tools": {"transport": "http", "url": f"http://127.0.0.1:{free_port()}/mcp"}}})
    [r] = client.session("tools", [{"method": "tools/list", "params": {}}], None)
    assert "cannot connect" in r["error"]["message"]


def test_unknown_servers_and_transports_are_unresolvable(tmp_path):
    with pytest.raises(Unresolvable):
        connect("tools", {})
    with pytest.raises(Unresolvable):
        connect("tools", {"mcp_servers": {"tools": {"transport": "carrier-pigeon"}}})
    with pytest.raises(Unresolvable):  # a connection secret this Worker cannot resolve
        connect("tools", {"mcp_servers": {"tools": {"transport": "http", "url": "http://x/mcp", "secret": "nope"}},
                          "resource_secrets_file": str(tmp_path / "none.json")} if (tmp_path / "none.json").write_text("{}") else {})
