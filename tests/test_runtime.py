"""The standard runtime's own state (runtime.py): the per-right invocation cache lives only while
the right's activation runs, and configuration is per Worker."""

from entelia_std import runtime


def test_once_per_right_and_forgotten_at_the_end():
    calls = []
    assert runtime.once(7, ["c", 1], lambda: calls.append(1) or "first") == "first"
    assert runtime.once(7, ["c", 1], lambda: calls.append(2) or "second") == "first"  # same right
    assert runtime.once(8, ["c", 1], lambda: "other right") == "other right"
    runtime._forget(7)  # what on_activation_end does for its right
    assert (7, '["c", 1]') not in runtime._invoked and (8, '["c", 1]') in runtime._invoked
    runtime._forget(8)
    assert calls == [1]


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
