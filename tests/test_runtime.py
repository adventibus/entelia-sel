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


def test_an_invocations_generation_is_read_from_a_commit_of_its_own_activation(monkeypatch):
    """follow-up 3: the Engine answers ``outcome`` only for the activation's own right (the SDK refuses another with
    ``ProgramError``, which ``committed_generation`` no longer swallows). ``own_commit``: the intent's commit when this
    activation made it (a Tool's ``SERVE``, commit then invoke); else this activation's last commit, made after the intent
    (the Sandbox's ``EXECUTE`` invokes what ``SERVE`` accepted earlier, after its C7a); none before any commit of it."""
    import pytest
    from entelia.errors import ProgramError
    from entelia.worker import ActivationOver

    class Ctx:                                  # an activation under right 7, its next commit ``n``
        right, n = 7, 3

        def outcome(self, x, n):
            if x != self.right:
                raise ProgramError("not this activation's right")
            return type("O", (), {"status": "rolled_back" if n == 0 else "applied", "generation": 4})()

    ctx = Ctx()
    monkeypatch.setattr(runtime, "current", lambda: ctx)
    assert runtime.own_commit([7, 1]) == (7, 1)                 # made by this activation
    assert runtime.own_commit([5, 9]) == (7, 2)                 # an earlier activation's: this one's last commit
    assert runtime.committed_generation(*runtime.own_commit([5, 9])) == 4
    ctx.n = 0
    assert runtime.own_commit([5, 9]) == (None, None)           # nothing committed here yet
    assert runtime.committed_generation(None, None) is None
    with pytest.raises(ProgramError):                           # never swallowed: a caller's error, not the Engine's
        runtime.committed_generation(5, 9)
    with pytest.raises(ActivationOver):
        runtime.committed_generation(7, 0)
