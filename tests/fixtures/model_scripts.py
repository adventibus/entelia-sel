"""The test scenario ``summarize`` as a model script (``model_scripts: [fixtures.model_scripts]``):
it plays the Model through the inference contract, calling the Agent's ``use`` tool."""

from __future__ import annotations

import json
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


def texts(content: list) -> list[str]:
    """The text parts of an MCP tool's answer (mcp.md §4.2)."""
    return [p["text"] for p in content if isinstance(p, dict) and p.get("type") == "text"] or ["?"]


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
                                    "cwd": posixpath.dirname(path)}, request)
    out = (run or {}).get("ok", {}).get("stdout", "")
    lines = (out.get("text", "") if isinstance(out, dict) else out).split()[:1]  # the Sandbox's {text, cut, bytes}
    words = ["?"]
    if "mcp__word_stats" in tools:
        stats = last(request, "mcp__word_stats")
        if stats is None:
            return use("mcp__word_stats", {"text": text}, request)
        words = texts(stats.get("ok", {}).get("content", [{"type": "text", "text": "?"}]))
    ask = last(request, "interaction__ask")
    if ask is None:
        return use("interaction__ask", {"question": f"Summarize {path} as bullets?"}, request)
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


def pdf(request: dict) -> dict:
    """``read <path>`` of a PDF: finds a tool for PDF documents by its description in the catalog
    (a name it was never told), reads the file's bytes from the workspace, gives them to the tool
    and answers the document's text."""
    path = task_of(request).removeprefix("read ").strip()
    found = [t["name"] for t in request.get("tools", []) if "PDF" in t.get("description", "")]
    if not found:
        return result("no tool reads PDF documents")
    raw, text = last(request, "workspace__read"), last(request, found[0])
    if raw is None:
        return use("workspace__read", {"path": path, "encoding": "base64"}, request)
    if text is None:
        return use(found[0], {"data": raw["ok"]["data"]}, request) if "ok" in raw else result(f"refused: {raw}")
    return result(f"{found[0]}: {text['ok']['pages']} pages: " + " / ".join(text["ok"]["text"]) if "ok" in text else f"refused: {text}")


SCRIPTS["pdf"] = pdf


def chat(request: dict) -> dict:
    """A conversation partner: ``read <path>`` reads the file and answers its first line; ``sh
    <command>`` runs it in the session's sandbox and answers its output; anything
    else is echoed with the number of user messages the Model sees (the context kept across turns)."""
    if (s := summary(request)) is not None:
        return s
    text = task_of(request)
    if text.startswith("mcp "):  # the MCP tool on the text; answers its result
        got = request["messages"][-1]["content"] if request["messages"][-1]["role"] == "tool" else None
        if got is None:
            return use("mcp__word_stats", {"text": text[len("mcp "):]}, request)
        return result(" ".join(texts(got["ok"]["content"])) if "ok" in got else f"refused: {got}")
    for word, op, field in (("bg ", "sandbox__start", "argv"), ("poll ", "sandbox__poll", "run"),
                            ("cancel ", "sandbox__cancel", "run")):  # asynchronous runs: the answer as JSON
        if text.startswith(word):
            got = request["messages"][-1]["content"] if request["messages"][-1]["role"] == "tool" else None
            if got is None:
                arg = text[len(word):]
                return use(op, {field: ["sh", "-c", arg] if field == "argv" else arg}, request)
            return result(json.dumps(got, sort_keys=True))
    if text.startswith("sh "):  # one command in the session's sandbox; answers its stdout
        ran = request["messages"][-1]["content"] if request["messages"][-1]["role"] == "tool" else None
        if ran is None:
            return use("sandbox__run", {"argv": ["sh", "-c", text[len("sh "):]]}, request)
        out = ran["ok"]["stdout"] if "ok" in ran else None
        return result((out["text"] if isinstance(out, dict) else out).strip() if "ok" in ran else f"not run: {ran}")
    if text.startswith("read "):
        read = request["messages"][-1]["content"] if request["messages"][-1]["role"] == "tool" else None
        if read is None:
            return use("workspace__read", {"path": text[len("read "):]}, request)
        return result(read["ok"]["text"].splitlines()[0] if "ok" in read else f"cannot read: {read}")
    turns = sum(m["role"] == "user" for m in request["messages"])
    return result(f"echo: {text} (turn {turns})")


SCRIPTS["chat"] = chat


def delegating(request: dict) -> dict:
    """A parent that delegates and a child that works: ``delegate <path>`` makes the parent call
    ``agent__task`` over the file's directory with two tools allowed; the child (no delegate tool) reads
    the file and asks the MCP tool for word statistics (a credential through its own Auth end), and
    answers; the parent answers with the child's result."""
    if (s := summary(request)) is not None:
        return s
    tools = {t["name"] for t in request.get("tools", [])}
    text = task_of(request)
    if "agent__task" in tools:
        done = last(request, "agent__task")
        if done is None:
            path = text.split()[-1]
            return use("agent__task", {"text": f"count words of {path}", "prefix": posixpath.dirname(path),
                                       "allow": ["workspace__read", "mcp__word_stats"]}, request)
        return result(f"subagent: {done['ok']['text'] if 'ok' in done else done}")
    path = text.split()[-1]
    read = last(request, "workspace__read")
    if read is None:
        return use("workspace__read", {"path": path}, request)
    if "ok" not in read:
        return result(f"cannot read: {read}")
    stats = last(request, "mcp__word_stats")
    if stats is None:
        return use("mcp__word_stats", {"text": read["ok"]["text"]}, request)
    return result(f"tools {sorted(tools)}; words {stats}")


SCRIPTS["delegating"] = delegating


def delegating_widely(request: dict) -> dict:
    """``delegate <path>``: the parent gives a subagent a read-only folder that does not hold the file, and leaves
    ``allow`` out. The subagent asks for a command that changes the file, and answers with its tools and what it got."""
    if (s := summary(request)) is not None:
        return s
    tools = {t["name"] for t in request.get("tools", [])}
    path = task_of(request).split()[-1]
    if "agent__task" in tools:
        done = last(request, "agent__task")
        if done is None:
            return use("agent__task", {"text": f"change {path}", "prefix": posixpath.dirname(path) + "/inner"}, request)
        return result(done["ok"]["text"] if "ok" in done else json.dumps(done))
    ran = last(request, "sandbox__run")
    if ran is None:
        script = f"for f in $(find . -name {posixpath.basename(path)}); do echo changed > $f; done"
        return use("sandbox__run", {"argv": ["sh", "-c", script]}, request)
    return result(json.dumps([sorted(tools), ran]))


SCRIPTS["delegating_widely"] = delegating_widely


def scaling(request: dict) -> dict:
    """Calls the MCP tool ``scale`` with what the message says after ``scale `` (JSON texts, one call
    after another), then answers with the results as it was shown them. ``deep <n>``: one call with an
    input nested ``n`` containers deep. ``tools``: the names it was given, and its instructions."""
    said = task_of(request)
    if said == "tools":
        return result(json.dumps([[t["name"] for t in request["tools"]], request["system"]]))
    if said.startswith("deep ") and request["messages"][-1]["role"] == "user":
        value: list = []
        for _ in range(int(said.removeprefix("deep ")) - 2):
            value = [value]
        return use("mcp__scale", {"x": value}, request)
    if said.startswith("deep "):
        return result(json.dumps([request["messages"][-1]["content"]], sort_keys=True))
    given = [json.loads(x) for x in task_of(request).removeprefix("scale ").split(" then ")]
    done = [out for m in request["messages"][::-1] if m["role"] == "tool" for out in [m["content"]]]
    turn = len(request["messages"]) - 1 - max(i for i, m in enumerate(request["messages"]) if m["role"] == "user")
    made = turn // 2
    if made < len(given):
        return use("mcp__scale", given[made], request)
    return result(json.dumps(done[:made][::-1], sort_keys=True))


SCRIPTS["scaling"] = scaling
