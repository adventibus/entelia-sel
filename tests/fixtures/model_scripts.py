"""The test scenario ``summarize`` as a model script (``model_scripts: [fixtures.model_scripts]``):
it plays the Model through the inference contract, calling the Agent's ``use`` tool."""

from __future__ import annotations

import posixpath
import re

from entelia_model.protocol import result


def steps(request: dict) -> list[tuple[str, str, dict, object]]:
    """``(tool, op, input, out)`` for each ``use`` call answered so far."""
    calls = {c["id"]: c["input"] for m in request["messages"] if m["role"] == "assistant"
             for c in m.get("calls", []) if c["name"] == "use"}
    return [(calls[m["id"]]["tool"], calls[m["id"]]["op"], calls[m["id"]]["input"], m["content"])
            for m in request["messages"] if m["role"] == "tool" and m["id"] in calls]


def last(request: dict, tool: str, op: str) -> object | None:
    return next((out for t, o, _, out in reversed(steps(request)) if (t, o) == (tool, op)), None)


def use(tool: str, op: str, inp: dict, request: dict) -> dict:
    return result(calls=[{"id": f"c{len(steps(request))}", "name": "use",
                          "input": {"tool": tool, "op": op, "input": inp}}])


def summarize(request: dict) -> dict:
    """Summarize a file named in the task: read it, count its lines in the session's sandbox over
    the file's directory, ask the MCP tool for word statistics with a credential reference, ask the
    user a question, answer. A step whose result is ``uncertain`` is asked again (the Agent declines
    to repeat it); a refused step is reported."""
    task = request["messages"][0]["text"]
    m = re.search(r"(/\S+)", task)
    if m is None:
        return result("no file named")
    path = m.group(1)
    read = last(request, "workspace", "read")
    if read is None:
        return use("workspace", "read", {"path": path}, request)
    if "ok" not in read:
        return result(f"cannot read {path}: {read}")
    text = read["ok"]["text"]
    run = last(request, "sandbox", "run")
    if run is None or "uncertain" in run:
        return use("sandbox", "run", {"argv": ["wc", "-l", posixpath.basename(path)],
                                      "dir": posixpath.dirname(path)}, request)
    lines = run.get("ok", {}).get("stdout", "").split()[:1]
    cred = last(request, "auth", "acquireCredential")
    if cred is None:
        return use("auth", "acquireCredential", {"resource": "mcp"}, request)
    words = ["?"]
    if "ok" in cred:
        stats = last(request, "mcp", "invoke")
        if stats is None:
            return use("mcp", "invoke", {"operation": "word_stats", "input": {"text": text},
                                         "cred": cred["ok"]["cred"]}, request)
        words = stats.get("ok", {}).get("content", ["?"])
    ask = last(request, "ui", "ask")
    if ask is None:
        return use("ui", "ask", {"question": f"Summarize {path} as bullets?"}, request)
    style = ask.get("ok", {}).get("answer")
    first = text.splitlines()[0] if text else ""
    return result(f"{first} | lines: {lines[0] if lines else '?'} | {words[0]} | style: {style}")


SCRIPTS = {"summarize": summarize}


def acme(request: dict) -> dict:
    """Uses the third party's ``acme`` tool on the task's text, then answers with its result."""
    echoed = last(request, "acme", "echo")
    if echoed is None:
        return use("acme", "echo", {"text": request["messages"][0]["text"]}, request)
    return result(f"acme said {echoed.get('ok', {}).get('echo', echoed)}")


SCRIPTS["acme"] = acme
