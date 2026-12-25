"""An MCP server over stdio whose tool takes and gives fractions, for the tests. It writes and keeps JSON
as text: what it was sent, and what it answers, is never turned into a float.

Usage: ``number_mcp_server.py <dir>``. Every ``tools/call`` is appended to ``<dir>/numbers.log`` as it came.
A call waits while ``<dir>/mcp-hold`` exists. A call with ``nested: n`` is answered with ``n`` lists in each
other; while ``<dir>/mcp-schema`` holds numbers, a tool ``deep-<n>`` is listed for each, with a schema nested so deep."""

import json
import os
import sys
import time

DIR = sys.argv[1]
TOOLS = """{"tools": [{"name": "scale", "description": "Scales.", "inputSchema": {"type": "object", "properties": {
  "factor": {"type": "number", "minimum": 0.10, "maximum": 2.5, "default": 0.5},
  "unit": {"enum": [0.25, 1.0, 1e-3]},
  "at": {"type": "object", "properties": {"x": {"type": "number", "default": 1.50}}}}}}]}""".replace("\n", "")
TEXT = '{"content": [{"type": "text", "text": "scaled by 0.30"}], "structuredContent": {"scaled": 0.30, "odd": NaN}}'
STRUCTURED = '{"content": [], "structuredContent": {"scaled": 0.30, "large": 1e400, "$number": "7"}}'



def nested_schema(n: int) -> str:
    """A schema ``n`` containers deep: its own object, ``properties``, then lists under a ``default``."""
    return '{"type": "object", "properties": {"x": {"default": ' + "[" * (n - 3) + "]" * (n - 3) + "}}}"


for line in sys.stdin:
    m = json.loads(line, parse_float=str)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        result = '{"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "numbers", "version": "0"}}'
    elif m["method"] == "tools/list":
        result = TOOLS
        if os.path.exists(path := os.path.join(DIR, "mcp-schema")):
            with open(path) as f:
                more = [f', {{"name": "deep-{n}", "description": "Deep.", "inputSchema": {nested_schema(int(n))}}}' for n in f.read().split()]
            result = TOOLS[:-2] + "".join(more) + "]}"
    else:
        with open(os.path.join(DIR, "numbers.log"), "a") as f:
            f.write(line)
        while os.path.exists(os.path.join(DIR, "mcp-hold")):
            time.sleep(0.05)
        asked = m["params"]["arguments"]
        n = asked.get("nested", 0)
        result = f'{{"content": [], "structuredContent": {"[" * n + "]" * n}}}' if n else \
            TEXT if asked.get("say") == "text" else STRUCTURED
    print(f'{{"jsonrpc": "2.0", "id": {m["id"]}, "result": {result}}}', flush=True)
