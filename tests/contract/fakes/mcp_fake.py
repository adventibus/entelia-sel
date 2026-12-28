"""An MCP server over stdio for the contract tests, written from the MCP protocol (JSON-RPC 2.0, one message per line).

Its argument is a directory: every ``tools/call`` is appended to ``mcp-calls.log`` there (tool, idempotency key,
whether the caller's credential came as ``MCP_TOKEN`` and matched ``secrets.json``'s ``mcp``). Tools:

- ``echo {text}``: ``text`` back as a text part, and ``structuredContent: {length}``;
- ``fail``: ``isError: true`` (the tool ran and reported a failure);
- ``boom``: JSON-RPC error -32603 (an internal error: not proof that nothing ran);
- ``bad``: JSON-RPC error -32602 (the tool did not run);
- ``die``: the process ends after the call ran, without answering;
- ``slow {s}``: answers after ``s`` seconds (default 10);
- ``picture``: a text part and an image part.
"""

import json
import os
import sys
import time

DIR = sys.argv[1]
SECRET = json.load(open(os.path.join(DIR, "secrets.json")))["mcp"]
SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}}
TOOLS = [{"name": n, "description": f"The {n} tool.", "inputSchema": SCHEMA}
         for n in ("echo", "fail", "boom", "bad", "die", "slow", "picture")]


def send(m: dict) -> None:
    print(json.dumps(m), flush=True)


def answer(m: dict, result=None, error=None) -> None:
    send({"jsonrpc": "2.0", "id": m["id"], **({"error": error} if error else {"result": result})})


def call(m: dict) -> None:
    p = m.get("params") or {}
    name, args = p.get("name"), p.get("arguments") or {}
    token = os.environ.get("MCP_TOKEN")
    with open(os.path.join(DIR, "mcp-calls.log"), "a") as f:
        f.write(json.dumps({"tool": name, "key": (p.get("_meta") or {}).get("idempotencyKey"),
                            "cred": token == SECRET, "args": args}) + "\n")
    if token != SECRET:
        answer(m, error={"code": -32001, "message": "unauthorized"})
    elif name == "echo":
        text = str(args.get("text", ""))
        answer(m, {"content": [{"type": "text", "text": text}], "structuredContent": {"length": len(text)}})
    elif name == "fail":
        answer(m, {"isError": True, "content": [{"type": "text", "text": "it failed"}]})
    elif name == "boom":
        answer(m, error={"code": -32603, "message": "boom"})
    elif name == "bad":
        answer(m, error={"code": -32602, "message": "bad arguments"})
    elif name == "die":
        os._exit(3)
    elif name == "slow":
        time.sleep(float(args.get("s", 10)))
        answer(m, {"content": [{"type": "text", "text": "slept"}]})
    elif name == "picture":
        answer(m, {"content": [{"type": "text", "text": "a picture"},
                               {"type": "image", "data": "AAAA", "mimeType": "image/png"}]})
    else:
        answer(m, error={"code": -32602, "message": f"unknown tool {name}"})


for line in sys.stdin:
    try:
        m = json.loads(line)
    except ValueError:
        continue
    if not isinstance(m, dict) or "id" not in m or "method" not in m:
        continue                       # a notification, or a response to us
    if m["method"] == "initialize":
        answer(m, {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                   "serverInfo": {"name": "contract-fake", "version": "0"}})
    elif m["method"] == "tools/list":
        answer(m, {"tools": TOOLS})
    elif m["method"] == "tools/call":
        call(m)
    elif m["method"] == "ping":
        answer(m, {})
    else:
        answer(m, error={"code": -32601, "message": "no such method"})
