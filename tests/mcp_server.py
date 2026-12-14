"""A minimal MCP server over stdio for the tests: one tool, ``word_stats``, which requires the
secret ``MCP_TOKEN`` in its environment to equal the ``mcp`` secret of the secrets file named by its
argument (the command line is committed data: it names the file, never the secret)."""

import json
import os
import sys

EXPECTED = json.load(open(sys.argv[1]))["mcp"]
LOG = os.path.join(os.path.dirname(sys.argv[1]), "mcp.log")  # every call with its idempotency key

for line in sys.stdin:
    try:
        m = json.loads(line)
    except ValueError:
        continue
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "test-mcp", "version": "0"}}
    elif m["method"] == "tools/list":
        result = {"tools": [{"name": "word_stats", "inputSchema": {"type": "object"}}]}
    elif m["method"] == "tools/call":
        if os.environ.get("MCP_TOKEN") != EXPECTED:
            result = {"isError": True, "content": [{"type": "text", "text": "unauthorized"}]}
        else:
            with open(LOG, "a") as f:
                f.write(json.dumps({"tool": m["params"]["name"], "pid": os.getpid(),
                                    "key": m["params"].get("_meta", {}).get("idempotencyKey")}) + "\n")
            text = m["params"]["arguments"].get("text", "")
            result = {"content": [{"type": "text", "text": f"words: {len(text.split())}"}]}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "no method"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}), flush=True)
