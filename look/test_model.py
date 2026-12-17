"""The Agent prototype with a real model (``openai/gpt-oss-20b`` through OpenRouter). Opt-in and billed:
``ENTELIA_REAL_MODEL=1`` and ``OPENROUTER_KEY``. The key is only in the Worker's secrets file, removed after."""
import json
import os

import pytest

import real_programs as RP
from model import Model, ModelState
from test_real import ALL, TOOLS, finish, system  # noqa: F401

pytest_plugins = ["entelia.testing"]
MODEL = "openai/gpt-oss-20b"
pytestmark = pytest.mark.skipif(not (os.environ.get("ENTELIA_REAL_MODEL") == "1" and os.environ.get("OPENROUTER_KEY")), reason="a real-model run")


def tool(description, **properties):
    return {"description": description, "input_schema": {"type": "object", "properties": {n: {"type": "string", "description": d} for n, d in properties.items()},
                                                         "required": list(properties)}}


def test_a_real_model_uses_the_tools_and_a_subagent(system, tmp_path):
    key = os.environ["OPENROUTER_KEY"]
    secret = tmp_path / "secrets.json"
    secret.write_text(json.dumps({"openrouter": key}))
    secret.chmod(0o600)
    model = Model()
    model.given = ModelState(target={"driver": "openai-compatible", "service": "openrouter"}, model=MODEL, options={"maxTokens": 2048})
    descs = {"workspace": {"ops": ["read", "write"], "tools": {"read": tool("Reads the notice of the depot and returns its text.", path="the name of the notice: notice.txt"),
                                                                "write": tool("Files a report under a name. It cannot be undone.", path="the name of the report")}},
             "agents": {"ops": ["delegate"], "tools": {"delegate": tool("Gives a task to a subagent, which has the workspace tools, and returns its answer.",
                                                                         task="what it has to do, complete in itself", prefix="the folder it may use: /x")}}}
    s = system(approve=["workspace__write"], model=model, descs=descs, resource_secrets_file=str(secret), text="The depot opens at 07:35 and closes at 19:10.",
               model_services={"openrouter": {"endpoint": "https://openrouter.ai/api/v1", "secret": "openrouter"}}, lease_ms=3000)
    try:
        s.worker("tools", TOOLS)
        s.worker("rest", [t for t in ALL if t not in TOOLS])
        out, closed = finish(s, ["Read the notice notice.txt with the workspace tool. At what time does the depot open? Answer with the time only.",
                                 "And when does it close? You have it already: do not read it again. Answer with the time only.",
                                 "File a report named r1 with the workspace write tool, once. Then say that it is done.",
                                 "Delegate this to a subagent: 'Read notice.txt with the workspace tool and answer with the closing time only.' "
                                 "Then tell me what it answered."], timeout=240)
        texts = [o["ok"]["text"] for o in out]
        print("\n".join(texts))
        assert "07:35" in texts[0] and "19:10" in texts[1] and "19:10" in texts[3]
        assert [e["path"] for e in s.effects()] == ["r1"] and closed == {"ok": {}}
        n, met = s.judge()
        print(n, "commits;", sum(met.values()), "obligations met")
        assert key not in json.dumps(s.admin.snapshot()) and key not in json.dumps(s.admin.journal())
        assert not [f for f in s.dir.rglob("*") if f.is_file() and key.encode() in f.read_bytes()]
    finally:
        secret.unlink()
