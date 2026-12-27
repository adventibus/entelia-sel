"""A minimal MCP server over stdio for the tests: one tool, ``word_stats``, which requires the
secret ``MCP_TOKEN`` in its environment to equal the ``mcp`` secret of the secrets file named by its
argument (the command line is committed data: it names the file, never the secret).

With ``--faults`` (docs/spec/executors/mcp.md II.10) it lists its tools in three pages (``nextCursor``), and
has a tool for each outcome: ``fails`` (``isError``), ``no_method`` (-32601), ``bad_params`` (-32602),
``internal`` (-32603), ``drop`` (the process ends after the call ran), ``garbage`` (an answer no client can
read), ``parts`` (typed parts and ``structuredContent``), ``slow`` (it answers after ``s`` seconds); and
``private``, listed only to a caller with the secret; ``ping_me`` and ``sample_me`` (not listed) send the client a
``ping`` or a ``sampling/createMessage`` request with the call's own id before answering, and answer the client's
response to it as their text. Files beside the secrets file change it: ``mcp-version``
(``word_stats`` changes), ``mcp-deep`` (a tool too deep to hold is listed), ``mcp-init-error`` (``initialize``
fails), ``mcp-no-drop`` (``drop`` answers). Every request's method goes to ``mcp-methods.log``."""

import json
import os
import sys
import time

EXPECTED = json.load(open(sys.argv[1]))["mcp"]
DIR = os.path.dirname(sys.argv[1])
LOG = os.path.join(DIR, "mcp.log")  # every call with its idempotency key
FAULTS = "--faults" in sys.argv[2:]
PAGES = [["word_stats", "fails", "no_method"], ["bad_params", "internal", "drop"], ["garbage", "parts", "slow"]]


def beside(name: str) -> str | None:
    path = os.path.join(DIR, name)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return f.read()


def tool(name: str) -> dict:
    if name == "deep":
        schema: dict = {"type": "object", "default": []}
        for _ in range(70):
            schema = {"type": "object", "default": [schema]}
        return {"name": name, "description": "Too deep.", "inputSchema": schema}
    said = "Counts words." + (beside("mcp-version") or "") if name == "word_stats" else f"The {name} tool."
    return {"name": name, "description": said, "inputSchema": {"type": "object"}}


def listed(params: dict) -> dict:
    if not FAULTS:
        return {"tools": [{"name": "word_stats", "inputSchema": {"type": "object"}}]}
    at = {None: 0, "p2": 1, "p3": 2}.get(params.get("cursor"), 0)
    names = list(PAGES[at])
    if at == 2:
        names += ["private"] if os.environ.get("MCP_TOKEN") == EXPECTED else []
        names += ["deep"] if beside("mcp-deep") is not None else []
    return {"tools": [tool(n) for n in names], **({"nextCursor": f"p{at + 2}"} if at < 2 else {})}


def answer(m: dict, result=None, error=None) -> None:
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], **({"error": error} if error else {"result": result})}), flush=True)


def fault(m: dict, name: str, arguments: dict) -> bool:
    """The answer of a fault tool, or False for ``word_stats``."""
    blob = "AAAA"
    if name == "fails":
        answer(m, {"isError": True, "content": [{"type": "text", "text": "quota exceeded"}]})
    elif name == "no_method":
        answer(m, error={"code": -32601, "message": "no tools/call"})
    elif name == "bad_params":
        answer(m, error={"code": -32602, "message": "unknown argument"})
    elif name == "internal":
        answer(m, error={"code": -32603, "message": "boom"})
    elif name == "drop" and beside("mcp-no-drop") is None:
        os._exit(1)
    elif name == "garbage":
        print("{not json", flush=True)
    elif name == "parts":
        answer(m, {"content": [{"type": "text", "text": "two parts"}, {"type": "image", "data": blob, "mimeType": "image/png"},
                               {"type": "resource_link", "uri": "file:///a", "name": "a", "mimeType": "text/plain"},
                               {"type": "resource", "resource": {"uri": "file:///b", "mimeType": "text/plain", "text": "bee"}},
                               {"type": "resource", "resource": {"uri": "file:///c", "blob": blob}},
                               {"type": "audio", "data": blob, "mimeType": "audio/wav"}],
                   "structuredContent": {"n": 1}})
    elif name == "slow":
        time.sleep(float(arguments.get("s", 5)))
        answer(m, {"content": [{"type": "text", "text": "slept"}]})
    elif name in ("ping_me", "sample_me"):
        method = "ping" if name == "ping_me" else "sampling/createMessage"
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "method": method, "params": {}}), flush=True)
        got = sys.stdin.readline()
        answer(m, {"content": [{"type": "text", "text": got.strip()}]})
    elif name in ("drop", "private"):
        answer(m, {"content": [{"type": "text", "text": name}]})
    elif name != "word_stats":
        answer(m, error={"code": -32602, "message": "unknown tool"})
    else:
        return False
    return True


for line in sys.stdin:
    try:
        m = json.loads(line)
    except ValueError:
        continue
    if "id" not in m:
        continue
    if FAULTS:
        with open(os.path.join(DIR, "mcp-methods.log"), "a") as f:
            f.write(json.dumps({"method": m["method"]}) + "\n")
    if m["method"] == "initialize":
        if FAULTS and beside("mcp-init-error") is not None:
            answer(m, error={"code": -32000, "message": "not today"})
            continue
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "test-mcp", "version": "0"}}
    elif m["method"] == "tools/list":
        result = listed(m.get("params") or {})
    elif m["method"] == "tools/call":
        if os.environ.get("MCP_TOKEN") != EXPECTED:
            result = {"isError": True, "content": [{"type": "text", "text": "unauthorized"}]}
        else:
            with open(LOG, "a") as f:
                f.write(json.dumps({"tool": m["params"]["name"], "pid": os.getpid(),
                                    "key": m["params"].get("_meta", {}).get("idempotencyKey")}) + "\n")
            if FAULTS and fault(m, m["params"]["name"], m["params"].get("arguments") or {}):
                continue
            text = m["params"]["arguments"].get("text", "")
            result = {"content": [{"type": "text", "text": f"words: {len(text.split())}"}]}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "no method"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}), flush=True)
