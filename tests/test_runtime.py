"""The standard runtime's own state (runtime.py): configuration is per Worker, and so is its health report."""

import json

from entelia_std import runtime


def test_configuration_is_per_worker():
    a = runtime.StdWorker("http://127.0.0.1:9", [], {"policy": "a"}, token="t")
    b = runtime.StdWorker("http://127.0.0.1:9", [], {"policy": "b"}, token="t")
    runtime.configure({"policy": "default"})
    try:
        assert runtime.config()["policy"] == "default"  # outside any activation
        token = runtime._worker_config.set(a.cfg)  # what a's on_activation does in its slot
        assert runtime.config()["policy"] == "a"
        runtime._worker_config.reset(token)
        assert b.cfg["policy"] == "b" and runtime.config()["policy"] == "default"
    finally:
        runtime.configure({})


def test_a_workers_health_report_is_also_a_file_and_its_name_may_have_a_slash(tmp_path):
    w = runtime.StdWorker("http://127.0.0.1:9", [], {"health_dir": str(tmp_path / "health")}, token="t", worker_id="tools-v2/1")
    w.report("effects", {"why": "fenced"})
    w.report("package_lock", None)
    said = lambda: json.loads((tmp_path / "health" / "tools-v2_1.json").read_text())  # noqa: E731
    assert said() == {"worker": "tools-v2/1", "ok": False, "effects": {"why": "fenced"}, "package_lock": None}
    w.report("effects", None)
    assert said()["ok"] is True
