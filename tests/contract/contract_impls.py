"""Which implementations each contract's tests run against: ``contract -> [Impl]``.

An entry names only what any deployment of an implementation names: its Worker packages, its Worker
configuration, and its executors by type name with their creation init (plain data). A later, independent
implementation of a contract is added here by one more entry; the tests do not change.

**Roles.** Each contract's tests ask an implementation for the ends below (the client holds the other end of
each). An entry must make them with exactly this meaning, through its creation init only.

- ``workspace``: ``manage`` the management end; ``rw`` a scoped end ``{prefix: "/", mode: "rw"}``; ``r`` a scoped end
  ``{prefix: "/pub", mode: "r"}``. Storage: a fresh empty resource on a filesystem (``env.dir / "storage"``),
  conditional changes offered, class `nonrepeatable` (workspace.md §6.1: shared paths).
- ``model``: ``use`` a calling end; ``manage`` the management end. The backend is the test's fake OpenAI-compatible
  Chat Completions server at ``env.model_url``; the model named ``env.model`` (default ``"fake"``); class ``read``
  unless ``env.model_effect`` names another; ``retry_s`` ``env.retry_s`` (default 2); ``max_attempts``
  ``env.max_attempts`` (default 16); ``budget`` ``env.budget`` (default null).
- ``sandbox``: ``manage`` the management end of a standalone Sandbox; ``policy.command_s`` 30.
- ``mcp``: ``use`` a bound end with every tool; ``manage`` the management end; ``auth`` a bound end of an Auth for
  principal ``alice`` whose policy lets her have a credential for resource ``mcp``. The server is the test's stdio
  MCP server (``fakes/mcp_fake.py``); ``timeout_s`` 3; class `nonrepeatable`.
- ``auth``: ``admin`` an admin end; ``alice`` a bound end of principal ``alice`` (policy: ``mcp`` allowed, ``other``
  not); ``operator`` the operator end. Resource ``mcp`` has a secret; class `nonrepeatable`.
- ``tool``: ``use`` a calling end; ``manage`` the creator's end (the only one whose ``stop`` notice counts). Class
  `nonrepeatable`, deadline fence ``env.deadline_ms`` (default 1000), its store a fresh directory (``env.store``, else
  ``env.dir / "notes"``). SEL has no Tool executor creatable by type (tool.md Part II's ``Tool`` is a base for other
  executors), so only independent implementations are listed.
- ``interaction``: ``present`` the presenter's (parent) end; ``ask`` and ``ask2`` two ask ends. ``expiry_ms`` default
  ``env.expiry_ms`` (default 600000).
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from pathlib import Path

from contract_harness import HERE, Impl

MCP_SECRET = "contract-mcp-secret-41c9"



# ---- SEL (entelia-sel's reference implementations) ------------------------------------------------------------


def _sel_workspace(ends, env):
    root = env.dir / "storage"
    root.mkdir(exist_ok=True)
    (root / ".entelia-resource").write_text(json.dumps({"resource": "files"}))   # the deployment's stamp
    return {"ws": ("std.workspace", {
        "resource": "files", "driver": "filesystem", "effect_class": "nonrepeatable", "conditional": True,
        "scopes": [{"end": ends.to("ws", "rw"), "prefix": "/", "mode": "rw"},
                   {"end": ends.to("ws", "r"), "prefix": "/pub", "mode": "r"}],
        "manage": ends.to("ws", "manage")})}


def _sel_model(ends, env):
    ends.to("model", "use")          # a calling end: the Model names none of them
    return {"model": ("std.model", {
        "target": {"driver": "openai-compatible", "endpoint": env.model_url}, "model": getattr(env, "model", "fake"),
        "effect": getattr(env, "model_effect", "read"), "retry_s": getattr(env, "retry_s", 2),
        "max_attempts": getattr(env, "max_attempts", 16), "budget": getattr(env, "budget", None),
        "manage": ends.to("model", "manage")})}


def _sel_sandbox(ends, env):
    driver = "bwrap" if shutil.which("bwrap") else "process"
    return {"box": ("std.sandbox", {"mode": "standalone", "connection": None, "driver": driver, "handover": ends.to("box", "manage"),
                                    "policy": {"command_s": 30, "background_s": 60}})}


def _sel_mcp(ends, env):
    return {"mcp": ("std.mcp", {"server": "fake", "resource": "mcp", "effect": "nonrepeatable", "ends": "bound",
                                "timeout_s": 3, "narrowed": [{"end": ends.to("mcp", "use")}],
                                "manage": ends.to("mcp", "manage")}),
            "auth": ("std.auth", {"domain": "", "admins": [], "effect": "nonrepeatable",
                                  "bound": [{"end": ends.to("auth", "auth"), "principal": "alice", "grants": None,
                                             "made": 0}]})}


def _sel_auth(ends, env):
    return {"auth": ("std.auth", {
        "domain": "", "effect": "nonrepeatable", "admins": [ends.to("auth", "admin")],
        "bound": [{"end": ends.to("auth", "alice"), "principal": "alice", "grants": None, "made": 0}],
        "operator": ends.to("auth", "operator"), "end_retry_ms": None, "operator_recheck_ms": None})}


def _sel_interaction(ends, env):
    present = ends.to("ui", "present")
    ends.to("ui", "ask")             # ask ends: the service names none of them
    ends.to("ui", "ask2")
    return {"ui": ("std.ui", {"parent": present, "expiry_ms": getattr(env, "expiry_ms", 600000)})}


def _secrets(env) -> dict:
    (env.dir / "secrets.json").write_text(json.dumps({"mcp": MCP_SECRET}))
    return {"resource_secrets_file": str(env.dir / "secrets.json"), "vault_dir": str(env.dir / "vault"),
            "policy": {"allow": {"alice": ["credential:mcp"]}}, "credential_scopes": {"mcp": "use"}}


def _sel_inprocess(config):
    """SEL in this process: what its Worker runtime (``entelia_std.runtime``) gives an activation, set as the default
    configuration (the Worker's configuration ``config(env)`` and an effect ledger of its own), each program's commit
    budget as a Worker gives it, and the MCP server processes it started ended after."""
    @contextmanager
    def setup(env, programs):
        from entelia.budget import Budget
        from entelia_std import bounds, effects, effects_admin, runtime
        ledger, ns = env.dir / "effects" / "tools.sqlite", effects.new_namespace()
        effects_admin.create(ledger, ns)
        before = dict(runtime.config())
        budgets = {p: p.__dict__.get("budget") for p in programs}
        runtime.configure({"effect_ledger": str(ledger), "system_namespace": ns, **config(env)})
        for p in programs:
            p.budget = (p.budget or Budget()).over(Budget(bytes=bounds.commit_bytes()))
        try:
            yield
        finally:
            for p, b in budgets.items():
                if b is None:
                    del p.budget
                else:
                    p.budget = b
            runtime.configure(before)
            if any(p.type == "std.mcp" for p in programs):
                from entelia_mcp import client
                client._end_all()
    return setup


def _sel(packages, build, config=lambda env: {}):
    return Impl("sel", packages, build, config, inprocess=_sel_inprocess(config))


SEL = {
    "workspace": _sel(["entelia/workspace", "entelia/core"], _sel_workspace,
                      lambda env: {"storage": {"files": str(env.dir / "storage")}}),
    "model": _sel(["entelia/model", "entelia/core"], _sel_model,
                  lambda env: {"model_endpoints": [env.model_url], "model_timeout_s": 5}),
    "sandbox": _sel(["entelia/sandbox", "entelia/core"], _sel_sandbox,
                    lambda env: {"sandbox_root": str(env.dir / "sandboxes")}),
    "mcp": _sel(["entelia/mcp", "entelia/auth", "entelia/core"], _sel_mcp,
                lambda env: {**_secrets(env), "mcp_servers": {"fake": {
                    "command": [sys.executable, str(HERE / "fakes" / "mcp_fake.py"), str(env.dir)]}}}),
    "auth": _sel(["entelia/auth", "entelia/core"], _sel_auth, _secrets),
    "interaction": _sel(["entelia/interaction", "entelia/core"], _sel_interaction),
}

# ---- independent implementations (independent/<name>/, written from Part I and the SDK only) ---------------------


def _indep_model(ends, env):
    ends.to("model", "use")
    return {"model": ("indep.model", {
        "target": {"endpoint": env.model_url}, "model": getattr(env, "model", "fake"),
        "effect": getattr(env, "model_effect", "read"), "retry_s": getattr(env, "retry_s", 2),
        "max_attempts": getattr(env, "max_attempts", 16), "budget": getattr(env, "budget", None),
        "manage": ends.to("model", "manage")})}


def _own_init_only(env, programs):
    """An independent implementation reads nothing a Worker gives (its creation init says all): nothing to set up."""
    return nullcontext()


def _store(env) -> Path:
    return Path(getattr(env, "store", None) or env.dir / "notes")


def _indep_tool(ends, env):
    ends.to("notes", "use")          # a calling end: the Tool names none of them
    return {"notes": ("indep.notes", {"store": str(_store(env)), "manage": ends.to("notes", "manage"),
                                      "effect_deadline_ms": getattr(env, "deadline_ms", 1000)})}


def _indep_tool_fault(env, op: str, when: str) -> None:
    """indep.notes' store reads one-shot faults from ``faults.json`` (independent/tool/src/indep_tool/store.py)."""
    d = _store(env)
    d.mkdir(parents=True, exist_ok=True)
    (d / "faults.json").write_text(json.dumps([{"op": op, "when": when}]))


INDEPENDENT = {
    "model": [Impl("indep", ["indep/model"], _indep_model, inprocess=_own_init_only)],
    "tool": [Impl("indep", ["indep/tool"], _indep_tool, faults=_indep_tool_fault, inprocess=_own_init_only)],
}

# Every test of tests/contract/test_contract_model.py applies to ``indep``: it declares no part of Part I not offered.

IMPLS: dict[str, list[Impl]] = {contract: [impl] for contract, impl in SEL.items()}
for _contract, _impls in INDEPENDENT.items():
    IMPLS.setdefault(_contract, []).extend(_impls)


# ---- independent implementations (independent/<name>/, written from Part I and the SDK only) -----------------


def _indep_workspace(ends, env):
    # the storage directory is named in the creation (this implementation reads no Worker configuration)
    root = Path(env.dir) / "indep-storage" if env.dir is not None else Path(tempfile.mkdtemp(prefix="indep-ws-"))
    return {"ws": ("indep.workspace", {
        "resource": "files", "root": str(root), "effect_class": "nonrepeatable", "conditional": True,
        "scopes": [{"end": ends.to("ws", "rw"), "prefix": "/", "mode": "rw"},
                   {"end": ends.to("ws", "r"), "prefix": "/pub", "mode": "r"}],
        "manage": ends.to("ws", "manage")})}


IMPLS["workspace"].append(Impl("indep", ["indep/workspace"], _indep_workspace, not_applicable={
    "test_upload_in_parts": "no multi-part uploads: describe.abilities.parts is null (workspace.md §4.3)"},
    inprocess=_own_init_only))


def of(contract: str) -> list[Impl]:
    return IMPLS[contract]

