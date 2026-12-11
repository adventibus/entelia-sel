"""External adapters (docs/spec/programs.md §2, §9–§12; security.md). Each is an implementation of
an external hypothesis, outside the model; the local implementations here are for single-machine
deployments and tests. Configuration comes from the Worker's ``runtime.config()``; secrets live in
the files it names, never in committed data.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import posixpath
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from . import runtime


def _cfg(name: str) -> Any:
    value = runtime.config().get(name)
    if value is None:
        raise RuntimeError(f"entelia_sel: the Worker configuration has no {name!r}")
    return value


# ---- ingress assertions (security.md §2.2–2.3; VerifiedAuth, SEL2) ----------------------------


def _key(path: str | None = None) -> bytes:
    return Path(path or _cfg("assertion_key_file")).read_bytes().strip()


def mint_assertion(key: bytes, sub: str, aud: str, ttl_s: float = 60.0, **claims: Any) -> str:
    """A signed, short-lived ingress assertion (the gateway's side)."""
    body = {"iss": "entelia-sel-gateway", "sub": sub, "aud": aud, "exp": time.time() + ttl_s, **claims}
    raw = base64.urlsafe_b64encode(json.dumps(body, sort_keys=True).encode()).decode()
    sig = hmac.new(key, raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def verify_assertion(token: Any, aud: str) -> dict | None:
    """The verified principal and claims, or ``None``: bad signature, expired, wrong audience."""
    if not isinstance(token, str) or token.count(".") != 1:
        return None
    raw, sig = token.split(".")
    if not hmac.compare_digest(hmac.new(_key(), raw.encode(), hashlib.sha256).hexdigest(), sig):
        return None
    try:
        body = json.loads(base64.urlsafe_b64decode(raw.encode()))
    except ValueError:
        return None
    if body.get("aud") != aud or not isinstance(body.get("exp"), (int, float)) or body["exp"] < time.time():
        return None
    return {k: v for k, v in body.items() if k not in ("aud", "exp")}


# ---- policy (Allow, SEL2) ------------------------------------------------------------------------


def allow(principal: str, action: str) -> bool:
    """``Allow(principal, action)`` from the Worker's policy: ``{"allow": {principal: [action, …]}}``,
    ``"*"`` for every action."""
    rules = runtime.config().get("policy", {}).get("allow", {})
    granted = rules.get(principal, [])
    return "*" in granted or action in granted


# ---- credential vault (H_cred, SEL9) -------------------------------------------------------------


def _vault() -> Path:
    d = Path(_cfg("vault_dir"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def vault_issue(resource: str, principal: str) -> str:
    """A credential reference ι for ``resource``; the secret stays in the vault."""
    secrets_file = json.loads(Path(_cfg("resource_secrets_file")).read_text())
    if resource not in secrets_file:
        raise KeyError(resource)
    iota = "cred-" + secrets.token_hex(12)
    (_vault() / iota).write_text(json.dumps({"resource": resource, "principal": principal}))
    return iota


def vault_resolve(iota: Any, resource: str) -> str | None:
    """The secret ι grants for ``resource``, or ``None`` (unknown, revoked, another resource)."""
    if not isinstance(iota, str) or not iota.startswith("cred-") or "/" in iota:
        return None
    try:
        grant = json.loads((_vault() / iota).read_text())
    except (OSError, ValueError):
        return None
    if grant.get("resource") != resource:
        return None
    return json.loads(Path(_cfg("resource_secrets_file")).read_text()).get(resource)


# ---- storage (H_W, SEL11) -------------------------------------------------------------------------


def norm(path: Any) -> str | None:
    if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
        return None
    n = posixpath.normpath(path)
    return "/" if n == "/" else n.rstrip("/")


def within(path: str, prefix: str) -> bool:
    return prefix == "/" or path == prefix or path.startswith(prefix + "/")


def host_path(root: str, path: str) -> Path:
    return Path(root) / path.lstrip("/")


def storage_read(root: str, path: str) -> str | None:
    try:
        return host_path(root, path).read_text()
    except (OSError, UnicodeDecodeError):
        return None


def storage_write(root: str, path: str, text: str) -> None:
    p = host_path(root, path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".part")
    tmp.write_text(text)
    os.replace(tmp, p)


def storage_list(root: str, path: str) -> list[str]:
    p = host_path(root, path)
    if not p.is_dir():
        return []
    return sorted(c.name + ("/" if c.is_dir() else "") for c in p.iterdir())


# ---- sandbox runtime (H_K; H_S: met by the ``bwrap`` runtime, NOT by ``local``: security.md §5) ------


def _bwrap(scratch: str) -> list[str]:
    """The ``bwrap`` runtime (H_S on Linux): every namespace unshared (no network, no host processes),
    system directories read-only, nothing of the host's files but those, the attached copy at
    ``/work`` and a private ``/tmp``; the process dies with the Worker."""
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            "--ro-bind", "/usr", "/usr", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--bind", scratch, "/work", "--chdir", "/work"]
    for link in ("bin", "lib", "lib64", "sbin"):
        if Path(f"/{link}").is_symlink():
            args += ["--symlink", os.readlink(f"/{link}"), f"/{link}"]
    return args + ["--setenv", "PATH", "/usr/bin:/bin", "--"]


def hold_while(path: str | None, limit_s: float = 60.0) -> None:
    """Tests: holds the calling backend while the file ``path`` exists (at most ``limit_s``)."""
    deadline = time.monotonic() + limit_s
    while path and Path(path).exists() and time.monotonic() < deadline:
        time.sleep(0.05)


def sandbox_run(argv: list[str], attached: dict | None, tag: Any = None, timeout_s: float = 30.0) -> dict:
    """Runs ``argv`` in a scratch directory holding a copy of the attached scope. ``sandbox_runtime``:
    ``local`` (the default; not an isolation boundary) or ``bwrap`` (isolated, ``_bwrap``). ``sandbox_log`` (configuration) records every start, for tests
    and audit; ``sandbox_hold_file`` holds a started run while the file exists (tests)."""
    with tempfile.TemporaryDirectory(prefix="entelia-sandbox-") as scratch:
        if attached is not None:
            src = host_path(attached["root"], attached["prefix"])
            if src.is_dir():
                shutil.copytree(src, scratch, dirs_exist_ok=True)
        cfg = runtime.config()
        if cfg.get("sandbox_log"):
            with open(cfg["sandbox_log"], "a") as f:
                f.write(json.dumps({"argv": argv, "tag": tag, "right": runtime.current_right()}) + "\n")
        hold_while(cfg.get("sandbox_hold_file"))
        command, cwd = (_bwrap(scratch) + argv, None) if cfg.get("sandbox_runtime") == "bwrap" else (argv, scratch)
        try:
            r = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout_s, check=False,
                               env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"} if cwd is None else None)
        except (OSError, subprocess.TimeoutExpired) as e:
            return {"exit": -1, "stdout": "", "stderr": str(e)}
        return {"exit": r.returncode, "stdout": r.stdout[-8192:], "stderr": r.stderr[-8192:]}


# ---- MCP client over stdio (H_MCP, SEL15) ---------------------------------------------------------


def mcp_session(command: list[str], requests: list[dict], secret: str | None) -> list[dict]:
    """One stdio session: ``initialize``, then the requests in order; the responses to them. The
    secret reaches the server through its environment only."""
    env = {**os.environ, **({"MCP_TOKEN": secret} if secret else {})}
    msgs = [
        {"jsonrpc": "2.0", "id": 0, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "entelia-sel", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        *({"jsonrpc": "2.0", "id": i + 1, **r} for i, r in enumerate(requests)),
    ]
    stdin = "".join(json.dumps(m) + "\n" for m in msgs)
    out = subprocess.run(command, input=stdin, capture_output=True, text=True, env=env, timeout=30, check=False)
    responses = {}
    for line in out.stdout.splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if isinstance(m, dict) and "id" in m:
            responses[m["id"]] = m
    return [responses.get(i + 1, {"error": {"message": "no response"}}) for i in range(len(requests))]


# ---- models (SEL16 harness; a real LLM adapter is product work) -----------------------------------

SCRIPTS: dict[str, Callable[[list[dict]], dict]] = {}


def script(name: str) -> Callable:
    def register(f: Callable[[list[dict]], dict]) -> Callable:
        SCRIPTS[name] = f
        return f
    return register


def scripted_model(name: str, transcript: list[dict]) -> dict:
    """A deterministic model: the next action as a function of the transcript. ``model_log``
    (configuration) records every inference, ``model_hold_file`` holds one while the file exists
    (tests)."""
    cfg = runtime.config()
    if cfg.get("model_log"):
        with open(cfg["model_log"], "a") as f:
            f.write(json.dumps({"steps": len(transcript), "right": runtime.current_right()}) + "\n")
    hold_while(cfg.get("model_hold_file"))
    if name not in SCRIPTS:
        return {"action": "final", "text": f"no model script {name!r}"}
    return SCRIPTS[name](transcript)


@script("echo")
def _echo(transcript: list[dict]) -> dict:
    return {"action": "final", "text": transcript[0]["text"] if transcript else ""}


# ---- Claude model adapter (SEL16, product) -----------------------------------------------------
#
# The transcript is rebuilt into a Messages request at every inference (the Model is stateless: the
# Agent's state holds the transcript). One client tool, ``use``, names a service, an operation and
# its input; an answer without a tool call is the final text. The API credential is the SDK's own
# (``ANTHROPIC_API_KEY`` or an ``ant auth login`` profile in the Worker's environment): never in a
# state, a message or the journal (security.md §2).

CLAUDE_TOOL = {
    "name": "use",
    "description": "Call one of the task's services: `tool` is the service name (e.g. workspace, "
                   "sandbox, mcp, ui), `op` its operation, `input` the operation's input object.",
    "input_schema": {"type": "object", "additionalProperties": False, "required": ["tool", "op", "input"],
                     "properties": {"tool": {"type": "string"}, "op": {"type": "string"},
                                    "input": {"type": "object"}}},
    "strict": True,
}
CLAUDE_SYSTEM = ("You carry out the user's task with the services you can call through the `use` tool. "
                 "Each tool result is the service's answer (ok, refused or uncertain). When the task "
                 "is done, or cannot be done, answer in plain text without calling a tool.")

_claude_client: Any = None


def claude_client() -> Any:
    """The Anthropic client (credentials from the Worker's environment); replaceable in tests."""
    global _claude_client
    if _claude_client is None:
        import anthropic
        _claude_client = anthropic.Anthropic()
    return _claude_client


def claude_messages(transcript: list[dict]) -> list[dict]:
    """The transcript as Messages turns: the task, then for each recorded step the ``use`` call and
    its result (ids ``s<i>``, deterministic, so the same transcript is the same request)."""
    messages: list[dict] = [{"role": "user", "content": transcript[0]["text"]}]
    for i, t in enumerate(transcript[1:]):
        if t.get("op") in ("lookup", "narrow"):
            continue  # the harness's own steps, not the model's
        call = {"type": "tool_use", "id": f"s{i}", "name": "use",
                "input": {"tool": t["tool"], "op": t["op"],
                          "input": {k: v for k, v in t.get("req", {}).items() if k != "op"}}}
        messages.append({"role": "assistant", "content": [call]})
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"s{i}", "content": json.dumps(t["out"], sort_keys=True)}]})
    return messages


def claude_model(transcript: list[dict]) -> dict:
    """The next action from Claude: a ``use`` call, or the final text. A refusal or an unusable
    answer is a final text saying so (never a guessed action)."""
    cfg = runtime.config()
    response = claude_client().beta.messages.create(
        model=cfg.get("claude_model", "claude-opus-5-5"),
        max_tokens=16000,
        thinking={"type": "adaptive"},
        output_config={"effort": cfg.get("claude_effort", "medium")},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=CLAUDE_SYSTEM,
        tools=[CLAUDE_TOOL],
        messages=claude_messages(transcript),
    )
    if response.stop_reason == "refusal":
        return {"action": "final", "text": "the model declined the task"}
    for block in response.content:
        if block.type == "tool_use" and block.name == "use":
            i = block.input
            if isinstance(i, dict) and isinstance(i.get("tool"), str) and isinstance(i.get("op"), str):
                return {"action": "tool", "tool": i["tool"], "op": i["op"], "input": i.get("input") or {}}
            return {"action": "final", "text": "the model gave an invalid call"}
    if response.stop_reason == "max_tokens":
        return {"action": "final", "text": "the model ran out of output"}
    return {"action": "final", "text": "".join(b.text for b in response.content if b.type == "text")}
