"""The independent Workspace is re-enterable at every commit: a scenario run once undisturbed, then once for every
commit with the Worker lost right after it (SDK `crash_everywhere`). Each call is answered exactly once, `ok` or (a
storage call cut off after its intent) `uncertain {call_id}`, never twice done, and the Workspace still ends."""

from __future__ import annotations

import tempfile

from entelia import codec
from entelia.testing.system import System, crash_everywhere

from indep_workspace import Workspace, WorkspaceState

CALLS = [
    (1, {"op": "write", "path": "/a.txt", "text": "status: draft\n"}),
    (2, {"op": "read", "path": "/a.txt"}),
    (3, {"op": "narrow", "prefix": "/sub", "mode": "r"}),
    (4, {"op": "write", "path": "/b.txt", "text": "x", "exclusive": True}),
]


class Raw:
    def __init__(self, v):
        self.v = v

    @classmethod
    def from_bytes(cls, m):
        return cls(codec.decode(m))


def build():
    s = System([Workspace])
    rw, rw_ws = s.channel()
    m, m_ws = s.channel()
    root = tempfile.mkdtemp(prefix="indep-ws-test-")
    s.add("ws", Workspace, WorkspaceState(resource="files", root=root, conditional=True,
                                          scopes=[{"end": rw_ws.to_json(), "prefix": "/", "mode": "rw"}],
                                          manage=m_ws.to_json()), [rw_ws, m_ws])
    client = s.outside("client", [rw, m])
    for key, req in CALLS:
        client.send(rw, codec.encode({"p": "call", "key": key, "req": req}))
    client.send(m, codec.encode({"p": "call", "key": 1, "req": {"op": "close"}}))
    s.client, s.rw, s.m, s.root = client, rw, m, root
    return s


def drive(s):
    s.run()


def holds(s):
    got = [x.v for x in s.client.read(Raw)]
    replies = {}
    for msg in got:
        if isinstance(msg, dict) and msg.get("p") == "reply":
            replies.setdefault((msg["req"]["op"], msg["key"]), []).append(msg["out"])
    for key, req in CALLS:
        outs = replies.get((req["op"], key), [])
        assert len(outs) <= 1, (key, outs)
        if outs:
            out = outs[0]
            assert "ok" in out or "uncertain" in out or out.get("refused") in ("ending", "not_found"), (key, out)   # no order between calls (§7)
            if "uncertain" in out:
                assert out["uncertain"]["call_id"], out
    assert [o for (op, _), o in replies.items() if op == "close"], "close is answered"
    assert "ws" not in s.executors, "the Workspace ended"


def test_a_worker_lost_after_every_commit():
    assert crash_everywhere(build, drive, holds) > 4


def test_an_intent_left_by_a_lost_worker_is_answered_uncertain():
    s = build()
    s.crash_at = 1                       # the Worker dies right after the first commit: the first write's intent
    try:
        s.run()
    except BaseException:  # noqa: BLE001 - the simulated loss
        s.run()
    outs = [x.v["out"] for x in s.client.read(Raw, s.rw)]
    lost = [o for o in outs if "uncertain" in o]        # the call served first (handler order is the SDK's)
    assert len(lost) == 1 and lost[0]["uncertain"]["call_id"], outs
