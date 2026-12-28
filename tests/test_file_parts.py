"""Files written in parts (programs.md §10.1), on both backends: whole or not at all, also after a kill
at every call the storage gets; wrong parts refused; uploads that do not mix; what nobody continues
removed. And reads, which need no effect ledger."""

from __future__ import annotations

import base64
import hashlib
import os
import signal
import time
from typing import Any

import pytest
from entelia.raw import Endpoint, Init
from entelia_std import effects, runtime
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_workspace import EffectClass, Limits, Scope, Workspace, WorkspaceState, parts, targets
from entelia_workspace.backend import OutOfScope
from entelia_workspace.storage import LocalStorage

from fixtures.files import unversioned
from fixtures.minio import minio, s3_storage  # noqa: F401
from inprocess import Bench

A, B = "/u/alice", "/u/bob"
END = Endpoint(Init(0), "+")
PATH = "/u/alice/docs/report.pdf"
SMALL = Limits(max_file_bytes=1 << 20)


@pytest.fixture(params=["local", "s3"])
def store(request, tmp_path):
    if request.param == "local":
        (tmp_path / "users").mkdir()
        yield LocalStorage({"storage": {"users": str(tmp_path / "users")}})
    else:
        m = request.getfixturevalue("minio")
        yield s3_storage(m["url"], root="p-" + hashlib.sha256(request.node.name.encode()).hexdigest()[:12])


def content(n: int, seed: int = 1) -> bytes:
    return hashlib.shake_256(str(seed).encode()).digest(n)


class Client:
    """An upload as the app makes it."""

    def __init__(self, store: Any, data: bytes, upload: str = "up-1", path: str = PATH, scope: str = A, mode: str = "rw",
                 limits: Limits = SMALL, **said: Any) -> None:
        self.store, self.data, self.scope, self.path, self.mode, self.limits = store, data, scope, path, mode, limits
        self.said = {"path": path, "upload": upload, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), **said}

    def call(self, op: str, **more: Any) -> dict:
        return Workspace.operate(self.store, "users", self.scope, self.mode, self.path, {"op": op, **self.said, **more}, self.limits)

    def part(self, at: int, n: int, data: bytes | None = None) -> dict:
        data = self.data[at:at + n] if data is None else data
        return self.call("write_part", offset=at, data=base64.b64encode(data).decode())

    def parts(self, n: int) -> None:
        for at in range(0, len(self.data), n):
            assert self.part(at, n) == P.ok({"next": min(at + n, len(self.data)), "size": len(self.data)})

    def now(self) -> bytes | None:
        return self.store.read_bytes("users", self.scope, self.path)

    def staged(self) -> list[str]:
        return sorted(rel for rel, _, _ in self.store.tree("users", parts.STAGE))


def test_a_file_in_parts_appears_whole_when_it_is_ended(store):
    old, c = content(10, 9), Client(store, content(2500))
    store.write("users", A, PATH, old)
    before = store.stat("users", A, PATH)["version"]
    for at in (0, 1000, 2000):
        assert c.part(at, 1000)["ok"]["next"] == min(at + 1000, 2500)
        assert c.now() == old and store.list("users", A, "/u/alice/docs") == ["report.pdf"]
        assert c.call("write_status")["ok"] == {"next": min(at + 1000, 2500), "ended": False, "part_bytes": parts.part_most(), "max_bytes": 1 << 20}
    out = c.call("write_end")
    assert c.now() == c.data and out == P.ok({"size": 2500, "version": store.stat("users", A, PATH)["version"]})
    assert out["ok"]["version"] != before
    assert [s.rsplit("/", 1)[1] for s in c.staged()] == ["ended"]
    # the same calls again change nothing, also when the file was replaced since
    store.write("users", A, PATH, b"newer")
    assert c.call("write_end") == out and c.now() == b"newer"
    assert c.part(0, 1000) == P.refused("ended") and c.call("write_status")["ok"]["ended"] is True


def test_every_part_may_be_sent_again(store):
    c = Client(store, content(2500))
    assert c.part(0, 1000) == c.part(0, 1000) == P.ok({"next": 1000, "size": 2500})
    c.part(1000, 1000)
    assert c.part(0, 1000) == P.ok({"next": 2000, "size": 2500})  # an earlier one, late
    assert c.part(0, 1000, b"x" * 1000) == {"refused": {"why": "part_conflict", "offset": 0}}
    c.part(2000, 500)
    assert "ok" in c.call("write_end") and c.now() == c.data


def test_wrong_parts_are_refused_and_the_old_file_stays(store):
    store.write("users", A, PATH, b"old")
    c = Client(store, content(2500))
    assert c.part(1000, 1000) == {"refused": {"why": "wrong_order", "next": 0}}
    c.part(0, 1000)
    for bad in (c.part(2000, 500), c.part(500, 1000), c.part(0, 400)):
        assert bad == {"refused": {"why": "wrong_order", "next": 1000}}
    assert c.call("write_end") == {"refused": {"why": "missing_part", "next": 1000}}
    assert c.part(1000, 0, b"x" * 1501) == {"refused": {"why": "beyond_size", "size": 2500}}
    c.part(1000, 1000)
    c.part(2000, 0, b"y" * 500)  # right in number, and not the file announced
    assert c.call("write_end") == P.refused("wrong_sha256") and c.now() == b"old" and c.staged() == []
    other = Client(store, c.data, size=2000)  # another total: another upload, with no part of the first one
    assert other.call("write_end") == {"refused": {"why": "missing_part", "next": 0}}
    for k, v in (("upload", ""), ("upload", "u" * 129), ("upload", None), ("size", -1), ("size", True), ("size", {"$number": "1.0"}),
                 ("sha256", "00"), ("sha256", None), ("sha256", "A" * 64)):
        for op in parts.OPS:
            assert Client(store, c.data, **{k: v}).call(op, offset=0, data="eA==") == {"refused": {"why": "bad_request", "field": k}}, (k, v)
    for k in ({"offset": -1}, {"offset": None}, {"offset": True}, {"data": "?"}, {"data": None}, {"data": ""}):
        assert c.call("write_part", **{"offset": 0, "data": "eA==", **k}) == {"refused": {"why": "bad_request", "field": next(iter(k))}}, k
    assert c.now() == b"old" and c.staged() == []


def test_parts_refusals_are_names_with_typed_details(store):
    """workspace.md change 7: every refusal of the parts is its name, then a typed detail where it has one; a storage
    that takes no file in parts is ``unsupported`` (no free text after the name, no ``not_supported``)."""
    c = Client(store, content(2500))
    c.part(0, 1000)
    got = [c.part(2000, 500), c.call("write_end"), c.part(1000, 0, b"x" * 1501), c.part(0, 1000, b"y" * 1000),
           Client(store, content(3001), limits=Limits(max_file_bytes=3000)).part(0, 10)]
    assert got == [{"refused": {"why": "wrong_order", "next": 1000}}, {"refused": {"why": "missing_part", "next": 1000}},
                   {"refused": {"why": "beyond_size", "size": 2500}}, {"refused": {"why": "part_conflict", "offset": 0}},
                   {"refused": {"why": "too_large", "size": 3001, "most": 3000}}]

    class NoParts:                          # a backend without ``place``
        pass
    assert Workspace.operate(NoParts(), "users", A, "rw", PATH, {"op": "write_part", **c.said, "offset": 0, "data": "eA=="}) == \
        {"refused": "unsupported"}
    for out in got:
        assert all(isinstance(v, int) for k, v in out["refused"].items() if k != "why"), out


def test_an_empty_file_has_no_part(store):
    c = Client(store, b"")
    assert c.call("write_end")["ok"]["size"] == 0 and c.now() == b""


def test_exclusive_works_as_for_one_write(store):
    c = Client(store, content(900))
    c.parts(400)
    assert "ok" in c.call("write_end", exclusive=True)
    same, other = Client(store, c.data, upload="up-2"), Client(store, content(900, 2), upload="up-3")
    for x in (same, other):
        x.parts(400)
    assert "ok" in same.call("write_end", exclusive=True)  # the same bytes: a retry
    assert other.call("write_end", exclusive=True) == other.call("write_end", exclusive=True) == P.refused("exists")
    assert c.now() == c.data
    again = Client(store, other.data, upload="up-4")
    again.parts(400)
    assert "ok" in again.call("write_end") and c.now() == other.data


def test_uploads_to_one_path_do_not_mix(store):
    """Also with one id, and from two scopes that hold the path."""
    one, two = Client(store, content(900)), Client(store, content(900, 2), upload="up-2")
    same_id, root = Client(store, content(900, 3)), Client(store, one.data, scope="/u")
    for at in (0, 400, 800):
        for c in (one, two, same_id):
            c.part(at, 400)
    assert root.call("write_end") == {"refused": {"why": "missing_part", "next": 0}}
    for c in (two, one, same_id):
        assert "ok" in c.call("write_end") and c.now() == c.data


def test_bounds_of_files_parts_and_what_is_staged(store):
    tight = Limits(max_file_bytes=3000, upload_bytes=2000)     # the executor's committed limits
    assert Client(store, content(3001), limits=tight).part(0, 10) == {"refused": {"why": "too_large", "size": 3001, "most": 3000}}
    one, two = Client(store, content(3000), limits=tight), Client(store, content(1500), upload="b", limits=tight)
    bob = Client(store, content(1500), path="/u/bob/x", scope=B, limits=tight)
    one.part(0, 1000)
    two.part(0, 900)
    assert two.part(900, 600) == {"refused": {"why": "quota", "staged": 1900, "most": 2000}}
    bob.parts(700)  # another scope's
    assert one.call("write_cancel") == one.call("write_cancel") == P.ok()
    two.part(900, 600)
    assert "ok" in two.call("write_end") and one.call("write_status")["ok"]["next"] == 0
    for i in range(parts.OPEN):
        assert "ok" in Client(store, content(20, i), upload=f"many-{i}").part(0, 10)
    assert Client(store, content(20, 99), upload="one-more").part(0, 10) == {"refused": {"why": "too_many_uploads", "most": parts.OPEN}}
    assert "ok" in Client(store, content(20, 3), upload="many-3").part(10, 10)
    big = Client(store, content(parts.part_most() + 1))
    assert big.part(0, parts.part_most() + 1) == {"refused": {"why": "too_large", "size": parts.part_most() + 1, "most": parts.part_most()}}


def test_answers_kept_are_bounded(store, monkeypatch):
    monkeypatch.setattr(parts, "KEPT", 3)
    for i in range(6):
        c = Client(store, content(5, i), upload=f"e{i}", path=f"/u/alice/e{i}")
        c.parts(5)
        c.call("write_end")
    assert len(c.staged()) == 3 and c.call("write_status")["ok"]["ended"]


def test_the_scope_is_checked_on_every_part(store):
    for c in (Client(store, b"abc", path="/u/bob/x"), Client(store, b"abc", path="/u/alice/../bob/x")):
        for op in ("write_part", "write_end"):
            with pytest.raises(OutOfScope):
                c.call(op, offset=0, data="YWJj")
    for op in ("write_part", "write_end", "write_cancel"):
        assert Client(store, b"abc", mode="r").call(op, offset=0, data="YWJj") == P.refused("read_only")
    store.write("users", A, "/u/alice/docs/in", "x")
    if isinstance(store, LocalStorage):
        assert Client(store, b"abc", path="/u/alice/docs").part(0, 3) == P.refused("not_a_file")
        top = store.dirs["users"]
        os.symlink(f"{top}/u/alice/docs/in", f"{top}/u/alice/alias")
        os.makedirs(f"{top}/u/bob")
        os.symlink(f"{top}/u/bob", f"{top}/u/alice/dir")
        for path in ("/u/alice/alias", "/u/alice/dir/x"):
            with pytest.raises(OutOfScope):
                Client(store, b"abc", path=path).part(0, 3)
    assert Client(store, b"abc").staged() == []


def test_a_link_put_in_the_way_before_the_end_is_not_followed(store):
    if not isinstance(store, LocalStorage):
        pytest.skip("S3 has no links")
    c, top = Client(store, b"abc"), store.dirs["users"]
    c.parts(3)
    os.makedirs(f"{top}/u/bob")
    os.makedirs(f"{top}/u/alice", exist_ok=True)
    os.symlink(f"{top}/u/bob", f"{top}/u/alice/docs")
    with pytest.raises(OutOfScope):
        c.call("write_end")
    assert os.listdir(f"{top}/u/bob") == []


def test_what_is_staged_is_no_users_and_no_sandboxs(tmp_path, monkeypatch):
    """The holder of the root scope neither lists, reads, writes nor deletes it; a Sandbox of that scope
    gets nothing of it, and its write-back leaves it alone."""
    from entelia_sandbox import attachment
    d = tmp_path / "w"
    d.mkdir()
    runtime.configure({"storage": {"users": str(d)}})
    store = LocalStorage({"storage": {"users": str(d)}})
    targets.stamp(store, "users")
    c = Client(store, b"abcdef", scope="/", path="/a.txt")
    c.part(0, 3)
    [staged] = [f"{parts.STAGE}/{s}" for s in c.staged()]
    monkeypatch.setattr(Workspace, "scope", staticmethod(lambda s, via: Scope(END, "/", "rw")))
    ws, s = Workspace(), WorkspaceState(resource="users")
    try:
        ask = lambda req: ws.invoke(s, Job(END, 1, req))  # noqa: E731
        store.write("users", "/", "/.entelia/mine", "x")
        assert ".entelia" not in ask({"op": "list", "path": "/"})["ok"]["names"]    # workspace.md §9: all of /.entelia
        for path in ("/.entelia", "/.entelia/mine", parts.STAGE, staged, f"{parts.STAGE}/new"):
            for op in ("list", "stat", "read", "write", "delete", "write_part"):
                assert ask({"op": op, "path": path, "text": "x"})["refused"]["why"] == "out_of_scope", (op, path)
        root = {"scope": {"prefix": "/", "mode": "rw"}, "excluded": []}   # whatever the issuer excludes
        assert not any(".entelia" in n for n in attachment.local_files(d, attachment.Excluded(root)))
        assert attachment.Excluded(root)(staged.lstrip("/"))
    finally:
        runtime.configure({})


# ---- killed at every call the storage gets ----------------------------------------------------------------

CALLS = ("open", "mkdir", "fsync", "replace", "link", "unlink", "rmdir", "stat", "listdir")


def killed_at(store: Any, n: int, act: Any) -> bool:
    """``act`` in a process of its own, killed (SIGKILL) just before its ``n``-th call to the storage; False
    if it made fewer, and ended."""
    pid = os.fork()
    if pid == 0:
        try:
            left = [n]

            def counted(real: Any) -> Any:
                def call(*a: Any, **kw: Any) -> Any:
                    left[0] -= 1
                    if left[0] < 0:
                        os.kill(os.getpid(), signal.SIGKILL)
                    return real(*a, **kw)
                return call
            if isinstance(store, LocalStorage):
                for name in CALLS:
                    setattr(os, name, counted(getattr(os, name)))
            else:
                from botocore.client import BaseClient
                BaseClient._make_api_call = counted(BaseClient._make_api_call)
            act()
            os._exit(0)
        except BaseException:  # noqa: BLE001 — told by the status
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    assert os.WIFSIGNALED(status) or os.WEXITSTATUS(status) == 0, status
    return os.WIFSIGNALED(status)


@pytest.mark.parametrize("exclusive", [False, True])
def test_a_kill_at_any_step_of_the_end_leaves_the_old_file_or_the_new_one(store, exclusive):
    """And the same call again, as the replaced Worker makes it, puts the file there."""
    old, n, seen = content(50, 7), 0, set()
    while True:
        path = f"/u/alice/k{n}/f"
        c = Client(store, content(900), upload=f"k{n}", path=path)
        if not exclusive:
            store.write("users", A, path, old)
        c.parts(400)
        was_killed = killed_at(store, n, lambda: c.call("write_end", exclusive=exclusive))
        now = c.now()
        assert now in (None if exclusive else old, c.data), n
        seen.add(now == c.data)
        assert store.list("users", A, f"/u/alice/k{n}") == (["f"] if now is not None else []), n
        out = c.call("write_end", exclusive=exclusive)
        assert out["ok"]["size"] == 900 and c.now() == c.data, n
        assert c.call("write_end", exclusive=exclusive) == out
        assert not [x for x in c.staged() if f"/{kept_name(c)}/" in x and parts.NAME.fullmatch(x.rsplit("/", 1)[1])], n  # no part left
        if not was_killed:
            break
        n += 1
    assert seen == {False, True} and n > 5  # killed before and after the file was there
    assert parts.sweep(store, "users", -1) > 0 and c.staged() == []  # and whatever the kills left goes


def test_a_kill_at_any_step_of_a_part_leaves_it_out_or_in(store):
    n = 0
    while True:
        c = Client(store, content(900), upload=f"k{n}", path=f"/u/alice/k{n}")
        c.part(0, 400)
        was_killed = killed_at(store, n, lambda: c.part(400, 400))
        assert c.call("write_status")["ok"]["next"] in (400, 800) and c.now() is None
        assert c.part(400, 400)["ok"]["next"] == 800 and c.part(800, 100)["ok"]["next"] == 900
        assert "ok" in c.call("write_end") and c.now() == c.data
        if not was_killed:
            break
        n += 1
    assert n > 2


def test_two_workers_end_one_upload_at_once(store):
    """Two Workers, or a Worker and the one that replaces it: the file is there once, and right."""
    import threading
    c = Client(store, content(900))
    c.parts(400)
    outs: list = []
    ts = [threading.Thread(target=lambda: outs.append(c.call("write_end"))) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert c.now() == c.data and any("ok" in o for o in outs)
    assert all("ok" in o or o["refused"]["why"] == "missing_part" for o in outs), outs
    assert "ok" in c.call("write_end")


# ---- abandoned --------------------------------------------------------------------------------------------


def test_uploads_nobody_continues_are_removed_by_the_sweep(store):
    """By the Workspace's guarded step (``parts.sweep``, workspace.md §5.1 (f)), never by a thread of the Worker; one
    that got a part within ``upload_ttl_s`` stays."""
    gone, kept = Client(store, content(900), upload="gone"), Client(store, content(9000), upload="kept")
    gone.part(0, 400)
    deadline, at, removed = time.monotonic() + 15, 0, 0
    while not removed:                  # the storage's clock says the age (S3: whole seconds)
        assert time.monotonic() < deadline
        at = kept.part(at, 100)["ok"]["next"]
        removed = parts.sweep(store, "users", 2.0)
        time.sleep(0.2)
    assert removed == 1
    assert kept.call("write_status")["ok"]["next"] == at > 0
    assert all(s.split("/")[1] == kept_name(kept) for s in kept.staged())
    assert gone.call("write_end")["refused"]["why"] == "missing_part" and gone.now() is None
    assert parts.sweep(store, "users", 2.0) == 0


def kept_name(c: Client) -> str:
    return parts.Upload(c.store, "users", c.scope, c.path, c.said).name


# ---- versions ------------------------------------------------------------------------------------------------


def test_a_reader_of_ranges_can_tell_that_the_file_changed(store):
    op = lambda **req: Workspace.operate(store, "users", A, "r", PATH, {"path": PATH, **req})["ok"]  # noqa: E731
    store.write("users", A, PATH, "0123456789")
    first = op(op="read", offset=0, length=4)
    assert first["text"] == "0123" and op(op="read", offset=4, length=4)["version"] == first["version"]
    assert op(op="read", offset=10, length=4) == {"text": "", "size": 10, "next": 10, "version": first["version"]}
    assert op(op="stat")["version"] == op(op="read")["version"] == first["version"]
    store.write("users", A, PATH, "abcdefghij")  # the same size
    later = op(op="read", offset=8, length=4, encoding="base64")
    assert later["version"] != first["version"] and later["version"] == op(op="stat")["version"]


# ---- reads need no ledger ---------------------------------------------------------------------------------------


def workspace() -> Bench:
    """Configured ``idempotent``: under ``nonrepeatable`` a read takes the ledger as every call does."""
    return Bench(Workspace, lambda own: WorkspaceState(resource="users", effect_class=EffectClass.IDEMPOTENT, scopes=[Scope(own.a, A, "rw")]))


@pytest.fixture
def users(tmp_path):
    """The storage ``users``, and the configuration that names it."""
    (tmp_path / "w").mkdir()
    cfg = {"storage": {"users": str(tmp_path / "w")}}
    local = LocalStorage(cfg)
    targets.stamp(local, "users")
    yield local, cfg
    runtime.configure({})


def test_reads_are_served_without_a_ledger_and_writes_are_not(users):
    """Under the class ``idempotent``, only what changes something is reserved."""
    local, cfg = users
    local.write("users", A, PATH, "hi")
    runtime.configure(cfg)  # no ``effect_ledger``
    b = workspace()
    up = {"upload": "u", "size": 1, "sha256": "0" * 64}
    outs = b.ask("a", *((key, {"path": PATH, **req}) for key, req in enumerate(
        ({"op": "read"}, {"op": "stat"}, {"op": "list", "path": A}, {"op": "write_status", **up}), 1)))
    assert len(outs) == 4 and all("ok" in out for out in outs.values()), outs
    assert all((k.st.value, k.call_id) == ("done", None) for k in b.state.record) and not b.state.ledger_id
    for req in ({"op": "write", "text": "x"}, {"op": "delete"}, {"op": "write_part", **up, "offset": 0, "data": "eA=="},
                {"op": "write_end", **up}, {"op": "write_cancel", **up}):  # ``attach`` is local: no storage call
        b = workspace()
        b.send("a", (9, {"path": PATH, **req}))
        with pytest.raises(effects.Unusable):
            b.s.run()
    assert unversioned(local.stat("users", A, PATH)) == {"kind": "file", "size": 2}


def test_a_read_passes_a_write_only_while_the_ledger_cannot_be_used(users, effect_ledger):
    local, cfg = users
    local.write("users", A, PATH, "old")
    calls = (1, {"op": "write", "path": PATH, "text": "new"}), (2, {"op": "read", "path": PATH})
    runtime.configure(cfg)
    b = workspace()
    b.send("a", *calls)
    for _ in range(2):  # it answers the read, then stops at the write; which is offered first changes with each right
        with pytest.raises(effects.Unusable):
            b.s.run()
    assert [(m.key, m.out["ok"]["text"]) for m in b.me.read(P.Reply)] == [(2, "old")]
    assert local.read_bytes("users", A, PATH) == b"old"
    runtime.configure({**effect_ledger, **cfg})
    assert b.ask("a")[1] and local.read_bytes("users", A, PATH) == b"new"
    outs = workspace().ask("a", *calls)
    assert outs[2]["ok"]["text"] == "new"  # in order


def test_a_part_is_one_idempotent_effect_and_its_bytes_stay_out_of_the_ledger(users, effect_ledger):
    runtime.configure({**effect_ledger, **users[1]})
    b = workspace()
    data = b"a part of the file"
    up = {"path": PATH, "upload": "u", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    part = {"op": "write_part", **up, "offset": 0, "data": base64.b64encode(data).decode()}
    assert b.ask("a", (1, part)) == {1: P.ok({"next": len(data), "size": len(data)})}
    assert b.ask("a", (2, {"op": "write_end", **up}))[2]["ok"]["size"] == len(data)
    raw = open(effect_ledger["effect_ledger"], "rb").read()
    assert b"write_part" in raw and part["data"].encode() not in raw and data not in raw
