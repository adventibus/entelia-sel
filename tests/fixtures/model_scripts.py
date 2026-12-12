"""The test scenario ``summarize`` as a model script (``model_scripts: [fixtures.model_scripts]``):
it plays the Model through the inference contract, calling the Agent's ``use`` tool."""

from __future__ import annotations

import posixpath
import re

from entelia_model.protocol import result


def steps(request: dict) -> list[tuple[str, dict, object]]:
    """``(tool, input, out)`` for each call answered so far (tools by their catalog names)."""
    calls = {c["id"]: c for m in request["messages"] if m["role"] == "assistant" for c in m.get("calls", [])}
    return [(calls[m["id"]]["name"], calls[m["id"]]["input"], m["content"])
            for m in request["messages"] if m["role"] == "tool" and m["id"] in calls]


def last(request: dict, tool: str) -> object | None:
    return next((out for t, _, out in reversed(steps(request)) if t == tool), None)


def use(tool: str, inp: dict, request: dict) -> dict:
    return result(calls=[{"id": f"c{len(steps(request))}", "name": tool, "input": inp}])


def task_of(request: dict) -> str:
    """The latest user message: the request the Agent is working on."""
    return next(m["text"] for m in reversed(request["messages"]) if m["role"] == "user")


def summary(request: dict) -> dict | None:
    """A compaction request (the Agent's summarizer prompt): a fixed summary naming what it saw."""
    if request.get("system", "").startswith("Summarize the conversation"):
        return result(f"summary of {len(request['messages'][0]['text'])} chars")
    return None


def summarize(request: dict) -> dict:
    """Summarize a file named in the task: read it, count its lines in the session's sandbox over
    the file's directory, ask the MCP tool for word statistics (the Agent gets the credential), ask
    the user a question, answer. A step whose result is ``uncertain`` is asked again (the Agent
    declines to repeat it); a refused step is reported."""
    if (s := summary(request)) is not None:
        return s
    tools = {t["name"] for t in request.get("tools", [])}
    m = re.search(r"(/\S+)", task_of(request))
    if m is None:
        return result("no file named")
    path = m.group(1)
    read = last(request, "workspace__read")
    if read is None:
        return use("workspace__read", {"path": path}, request)
    if "ok" not in read:
        return result(f"cannot read {path}: {read}")
    text = read["ok"]["text"]
    run = last(request, "sandbox__run")
    if "sandbox__run" in tools and (run is None or "uncertain" in run):
        return use("sandbox__run", {"argv": ["wc", "-l", posixpath.basename(path)],
                                    "dir": posixpath.dirname(path)}, request)
    lines = (run or {}).get("ok", {}).get("stdout", "").split()[:1]
    words = ["?"]
    if "mcp__word_stats" in tools:
        stats = last(request, "mcp__word_stats")
        if stats is None:
            return use("mcp__word_stats", {"text": text}, request)
        words = stats.get("ok", {}).get("content", ["?"])
    ask = last(request, "ui__ask")
    if ask is None:
        return use("ui__ask", {"question": f"Summarize {path} as bullets?"}, request)
    style = ask.get("ok", {}).get("answer")
    first = text.splitlines()[0] if text else ""
    return result(f"{first} | lines: {lines[0] if lines else '?'} | {words[0]} | style: {style}")


SCRIPTS = {"summarize": summarize}


def acme(request: dict) -> dict:
    """Uses the third party's ``acme`` tool on the task's text, then answers with its result."""
    echoed = last(request, "acme__echo")
    if echoed is None:
        return use("acme__echo", {"text": task_of(request)}, request)
    return result(f"acme said {echoed.get('ok', {}).get('echo', echoed)}")


SCRIPTS["acme"] = acme


def chat(request: dict) -> dict:
    """A conversation partner: ``read <path>`` reads the file and answers its first line; anything
    else is echoed with the number of user messages the Model sees (the context kept across turns)."""
    if (s := summary(request)) is not None:
        return s
    text = task_of(request)
    if text.startswith("read "):
        read = request["messages"][-1]["content"] if request["messages"][-1]["role"] == "tool" else None
        if read is None:
            return use("workspace__read", {"path": text[len("read "):]}, request)
        return result(read["ok"]["text"].splitlines()[0] if "ok" in read else f"cannot read: {read}")
    turns = sum(m["role"] == "user" for m in request["messages"])
    return result(f"echo: {text} (turn {turns})")


SCRIPTS["chat"] = chat
