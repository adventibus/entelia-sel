"""Gate item 28: the Model service against an independent inference process on this machine, not
a hosted API. The process is any OpenAI-compatible server the operator runs (vLLM, llama.cpp's
server, ``transformers serve``); the Model service reaches it as a configured service
(``model_services``), by the same ``openai-compatible`` driver as a hosted one, so nothing of the
Agent or the Model program changes.

Opt-in: ``ENTELIA_LOCAL_INFERENCE`` (the server's ``/v1`` URL) and ``ENTELIA_LOCAL_MODEL`` (the
model it serves), and ``ENTELIA_LOCAL_INFERENCE_PID`` (the server's process, which the test stops
and the operator's command restarts: ``ENTELIA_LOCAL_INFERENCE_CMD``). Measured here with
``transformers serve`` on CPU and Qwen2.5-0.5B-Instruct. A small model's answers vary, so the
checks are on what the system guarantees: the request reaches the process through the Model
service, a committed answer comes back, and while the process is gone a turn's inference is a
transient failure (directive finding #6): tried again after a backoff, never answered as a
failure, so the turn completes once the operator has restarted the process."""

from __future__ import annotations

import os
import signal
import subprocess
import time

import httpx
import pytest

ALICE = "tok-alice"
URL = os.environ.get("ENTELIA_LOCAL_INFERENCE", "")
MODEL = os.environ.get("ENTELIA_LOCAL_MODEL", "")

pytestmark = pytest.mark.skipif(not (URL and MODEL), reason="set ENTELIA_LOCAL_INFERENCE and ENTELIA_LOCAL_MODEL")


def local_model(doc: dict) -> None:
    doc["services"]["model"]["init"] = {"target": {"driver": "openai-compatible", "service": "local"},
                                        "model": MODEL, "options": {"maxTokens": 256}}


def post(d, sid: str, key: str, timeout: float = 600, **body) -> dict:
    status, out = d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": key, **body})
    assert status == 202, out
    return d.done(ALICE, sid, key, timeout=timeout)["result"]


def served() -> bool:
    try:
        return httpx.get(URL.rstrip("/") + "/models", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.mark.definition(local_model, {})
@pytest.mark.worker_config({"model_services": {"local": {"endpoint": URL}}, "model_timeout_s": 300})
def test_a_local_inference_process_serves_the_agent_and_its_loss_is_reported(deployment):
    d = deployment
    sid = d.session(ALICE)
    assert post(d, sid, "c1", op="open") == {"ok": {"conversation": "c1"}}
    first = post(d, sid, "m1", op="message", conversation="c1", text="Answer with one word: what colour is the sky?")
    assert "ok" in first and first["ok"]["text"].strip(), first
    [model] = [x for _, t, x, _ in d.states() if t == "std.model"]
    assert any(e.get("out", {}).get("ok") for e in model["record"]), model["record"][-1:]

    pid = int(os.environ.get("ENTELIA_LOCAL_INFERENCE_PID", "0"))
    cmd = os.environ.get("ENTELIA_LOCAL_INFERENCE_CMD", "")
    if not (pid and cmd):
        return
    os.kill(pid, signal.SIGTERM)  # the independent process is lost
    until = time.monotonic() + 30
    while served() and time.monotonic() < until:
        time.sleep(0.5)
    status, out = d.call("POST", f"/v1/sessions/{sid}/requests", ALICE,
                         {"key": "m2", "op": "message", "conversation": "c1", "text": "Answer with one word: what colour is snow?"})
    assert status == 202, out
    time.sleep(10)  # the inference fails meanwhile: tried again, the turn waits
    pending = d.call("GET", f"/v1/sessions/{sid}/requests/m2", ALICE)[1]
    assert pending["status"] == "dispatched", pending
    restarted = subprocess.Popen(cmd, shell=True, start_new_session=True,  # the operator's command, as given
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        again = d.done(ALICE, sid, "m2", timeout=600)["result"]
        assert "ok" in again and again["ok"]["text"].strip() and not again["ok"]["text"].startswith("the model failed"), again
        [model] = [x for _, t, x, _ in d.states() if t == "std.model"]
        assert not any("refused" in (e.get("out") or {}) for e in model["record"]), model["record"]  # nothing failed
        logs = "".join(p.read_text(errors="replace") for p in d.dir.glob("worker-*.log"))
        assert "transient failure" in logs  # tried again after a backoff while it was gone
    finally:
        os.killpg(restarted.pid, signal.SIGTERM)
