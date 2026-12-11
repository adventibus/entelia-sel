"""The demonstration model script ``summarize`` (tests and examples), registered with the scripted
model adapter."""

from __future__ import annotations

import posixpath
import re

from entelia_sel import adapters as A


def _last(transcript: list[dict], tool: str, op: str) -> dict | None:
    for t in reversed(transcript):
        if t.get("role") == "tool" and t.get("tool") == tool and t.get("op") == op:
            return t
    return None


@A.script("summarize")
def summarize(transcript: list[dict]) -> dict:
    """Summarize a file named in the task: read it, count its lines in the session's sandbox over
    the file's directory, ask the MCP tool for word statistics with a credential reference, ask the user a
    question, answer. A step whose result is ``uncertain`` is asked again (a new key); a refused
    step is reported."""
    m = re.search(r"(/\S+)", transcript[0]["text"])
    if m is None:
        return {"action": "final", "text": "no file named"}
    path = m.group(1)
    read = _last(transcript, "workspace", "read")
    if read is None:
        return {"action": "tool", "tool": "workspace", "op": "read", "input": {"path": path}}
    if "ok" not in read["out"]:
        return {"action": "final", "text": f"cannot read {path}: {read['out']}"}
    text = read["out"]["ok"]["text"]
    run = _last(transcript, "sandbox", "run")
    if run is None or "uncertain" in run["out"]:
        return {"action": "tool", "tool": "sandbox", "op": "run",
                "input": {"argv": ["wc", "-l", posixpath.basename(path)], "dir": posixpath.dirname(path)}}
    lines = run["out"].get("ok", {}).get("stdout", "").split()[:1]
    cred = _last(transcript, "auth", "acquireCredential")
    if cred is None:
        return {"action": "tool", "tool": "auth", "op": "acquireCredential", "input": {"resource": "mcp"}}
    words = ["?"]
    if "ok" in cred["out"]:
        stats = _last(transcript, "mcp", "invoke")
        if stats is None:
            return {"action": "tool", "tool": "mcp", "op": "invoke",
                    "input": {"operation": "word_stats", "input": {"text": text}, "cred": cred["out"]["ok"]["cred"]}}
        words = stats["out"].get("ok", {}).get("content", ["?"])
    ask = _last(transcript, "ui", "ask")
    if ask is None:
        return {"action": "tool", "tool": "ui", "op": "ask", "input": {"question": f"Summarize {path} as bullets?"}}
    style = ask["out"].get("ok", {}).get("answer")
    first = text.splitlines()[0] if text else ""
    return {"action": "final",
            "text": f"{first} | lines: {lines[0] if lines else '?'} | {words[0]} | style: {style}"}
