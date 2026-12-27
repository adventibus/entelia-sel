"""The Sandbox's runtime backends (sandbox.md II §6, version 3) and its holder modules of the attachment kinds
(attachment.md §4.3): ``BwrapRuntime`` and ``ContainerRuntime`` isolate, ``LocalRuntime`` does not (stated); a
runtime is reached by its creation ID and never made twice; each failure is ``NotAttachable`` before a command,
``Unknown`` once it may have run; ``exec`` runs only the command, the pull (``refresh``) and the conditional
write-back (``write_back``) are steps of their own, and a write-back cut short is finished by the next without
overwriting another writer's change; ``dispose`` reports what it proved of the processes and of the home apart."""

import os
import shutil
import subprocess
import time

import pytest
from entelia_sandbox import attachment as A
from entelia_sandbox.attachment import NotAttachable
from entelia_sandbox.backend import Gone, NotWritten, UnknownRun, Unsupported, effective, unenforceable
from entelia_sandbox.runtimes import BwrapRuntime, ContainerRuntime, LocalRuntime
from entelia_std import runtime as activation
from entelia_std.tool import Unknown

needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap is not installed")


def _docker_ok() -> bool:
    return shutil.which("docker") is not None and subprocess.run(
        ["docker", "image", "inspect", "alpine:3"], capture_output=True, check=False).returncode == 0


needs_docker = pytest.mark.skipif(not _docker_ok(), reason="docker with the alpine:3 image is not available")
DRIVERS = [LocalRuntime, pytest.param(BwrapRuntime, marks=needs_bwrap), pytest.param(ContainerRuntime, marks=needs_docker)]


def att(prefix: str = "/scope", mode: str = "rw", kind: str = "filesystem/v1", resource: str = "r", **more) -> dict:
    """An attachment as an issuer answers it (attachment.md §4.1)."""
    return {"kind": kind, "connection": "copy", "resource": resource, "scope": {"prefix": prefix, "mode": mode},
            "excluded": ["/.entelia-resource", "**/.entelia"], "versions_return": True,
            "conditional": {"replace": True, "delete": kind == "filesystem/v1"}, "proof": False, "credential": None,
            "enforced": "holder", **more}


def pol(rt, **limits) -> dict:
    return effective(rt.describe(), limits)


def cid() -> str:
    return "rt-" + os.urandom(4).hex()


def up(rt, attachment, **limits) -> tuple[str, dict]:
    """A new runtime: its backend ID and the policy in force."""
    p = pol(rt, **limits)
    return rt.ensure(cid(), 0, attachment, p, True)["backend_id"], p


def command(rt, bid: str, argv: list, rel: str, env: dict, timeout_s: float, a: dict | None, p: dict) -> dict:
    """A command as the Sandbox's steps make it: the pull (``EXECUTE``), the command, the write-back (``SYNC``);
    ``changes`` as a ``run`` answers them (None when nothing is written back)."""
    pulled = rt.refresh(bid, a, p) if a is not None else None
    out = rt.exec(bid, argv, rel, env, timeout_s, p)
    wrote = rt.write_back(bid, a, None) if a is not None else None
    if wrote is None:
        return {**out, "changes": None}
    return {**out, "changes": {"written": wrote["written"], "deleted": wrote["deleted"], "not_deleted": wrote["not_deleted"],
                               "conflicts": sorted(set(pulled["conflicts"]) | set(wrote["conflicts"])),
                               "pulled": pulled["pulled"], "complete": bool(wrote["complete"] and pulled["complete"])}}


def text(out: dict, stream: str = "stdout") -> str:
    return out[stream]["text"]


@pytest.fixture
def store(tmp_path):
    (tmp_path / "scope").mkdir()
    (tmp_path / "scope" / "f.txt").write_text("a\nb\n")
    (tmp_path / "outside.txt").write_text("host secret")
    (tmp_path / ".entelia-resource").write_text('{"resource": "r"}')  # its identity, as deployed
    return tmp_path


def cfg_of(store, tmp_path=None, **more) -> dict:
    return {"sandbox_storage": {"r": str(store)}, "sandbox_root": str((tmp_path or store) / "boxes"), **more}


# ---- abilities and policy -------------------------------------------------------------------------------------------


def test_each_driver_states_what_it_enforces_and_a_limit_it_cannot_is_named():
    d = LocalRuntime.describe()
    assert d["isolation"] == "none" and d["proves_ended"] == "never" and d["network"] == "open"
    assert unenforceable(d, {"isolation": "container"}, "rw", "copy") == "isolation"
    assert unenforceable(d, {"network": "none"}, "standalone", None) == "network"
    assert unenforceable(d, {"memory_mb": 64}, "rw", "copy") == "memory_mb"
    assert unenforceable(d, {}, "r", "direct") == "connection"
    assert unenforceable(d, {}, "standalone", "copy") == "connection"
    c = ContainerRuntime.describe()
    assert unenforceable(c, {"memory_mb": 64, "isolation": "namespaces"}, "rw", "copy") is None and c["suspend"] is True
    assert BwrapRuntime.describe()["proves_ended"] == "always"
    # change 12: what a release can prove, no ``reclaim``, and the timed settings that need ``suspend``
    assert (d["release"], BwrapRuntime.describe()["release"], c["release"]) == ("home", "per_command", "confirmed")
    assert not any("reclaim" in x or "idle_s" in x.get("enforces", []) or "lifetime_s" in x.get("enforces", [])
                   for x in (d, c, BwrapRuntime.describe()))
    assert unenforceable(d, {}, "standalone", None, timed={"idle_ms": 60_000}) == "idle_ms"
    assert unenforceable(d, {}, "standalone", None, timed={"lifetime_ms": 60_000}) == "lifetime_ms"
    assert unenforceable(d, {}, "standalone", None, timed={"lifetime_ms": 60_000}, data="disposable") is None
    assert unenforceable(d, {}, "rw", "copy", timed={"lifetime_ms": 60_000}) is None   # attached: released, made again
    assert unenforceable(c, {}, "standalone", None, timed={"idle_ms": 60_000, "lifetime_ms": 60_000}) is None


def test_a_worker_without_the_drivers_installation_is_not_here(tmp_path):
    with pytest.raises(activation.NotHere):
        ContainerRuntime({"sandbox_container_cli": "/nonexistent/docker"}).installed()


# ---- isolation (H_S) ------------------------------------------------------------------------------------------------


@needs_bwrap
def test_bwrap_isolates(store):
    rt = BwrapRuntime(cfg_of(store))
    bid, p = up(rt, att(mode="r"))
    run = lambda *argv: command(rt, bid, list(argv), "", {}, 10, att(mode="r"), p)  # noqa: E731
    assert text(run("wc", "-l", "f.txt")).split()[0] == "2"
    assert run("cat", str(store / "outside.txt"))["exit"] != 0  # the host's files are not there
    assert run("cat", "/etc/hostname")["exit"] != 0
    assert text(run("ls", "/proc")).split().count("1") == 1  # its own pid namespace
    net = text(run("cat", "/proc/net/dev"))
    assert [line.split(":")[0].strip() for line in net.splitlines()[2:]] == ["lo"]  # no network but loopback
    local = LocalRuntime(cfg_of(store))
    lbid, lp = up(local, None)
    assert text(local.exec(lbid, ["cat", str(store / "outside.txt")], "", {}, 10, lp)) == "host secret"


@needs_docker
def test_a_container_isolates_and_sees_the_scope_only(store):
    rt = ContainerRuntime(cfg_of(store))
    a = att(mode="r")
    bid, p = up(rt, a)
    try:
        run = lambda *argv: command(rt, bid, list(argv), "", {}, 20, a, p)  # noqa: E731
        assert text(run("wc", "-l", "f.txt")).split()[0] == "2"
        assert run("cat", str(store / "outside.txt"))["exit"] != 0
        net = text(run("cat", "/proc/net/dev"))
        assert [line.split(":")[0].strip() for line in net.splitlines()[2:]] == ["lo"]
        assert text(run("id", "-u")).strip() not in ("", "0")  # never root
        assert run("touch", "/etc/x")["exit"] != 0  # read-only root
    finally:
        rt.dispose(bid)


# ---- the runtime's identity (§5.2) ----------------------------------------------------------------------------------


@pytest.mark.parametrize("runtime", DRIVERS)
def test_a_runtime_is_reached_by_its_creation_id_and_never_made_twice(runtime, store):
    rt = runtime(cfg_of(store))
    c, p = cid(), pol(runtime)
    assert rt.lookup(c) is None and rt.ensure(c, 0, None, p, False) is None   # standalone: absent, not made
    first = rt.ensure(c, 0, None, p, True)
    assert first["found"] == "created" and rt.lookup(c) == first["backend_id"]
    again = runtime(cfg_of(store)).ensure(c, 0, None, p, True)   # a replacement Worker
    assert again == {"backend_id": first["backend_id"], "found": "reused"}
    out = command(rt, first["backend_id"], ["sh", "-c", "echo $A > own.txt; cat own.txt"], "", {"A": "x"}, 20, None, p)
    assert out["exit"] == 0 and text(out) == "x\n" and out["changes"] is None
    assert rt.dispose(c)["home"] == "deleted" and rt.dispose(c)["home"] == "deleted" and rt.lookup(c) is None
    second = rt.ensure(c, 1, None, p, True)
    assert second["backend_id"] != first["backend_id"]           # made again: another backend ID
    with pytest.raises(Gone):                                     # the old runtime is not this one
        command(rt, first["backend_id"], ["true"], "", {}, 5, None, p)
    rt.dispose(c)


def test_a_command_times_out_with_no_exit_and_takes_its_children_along(store, tmp_path):
    rt = LocalRuntime(cfg_of(store, tmp_path))
    bid, p = up(rt, None)
    out = command(rt, bid, ["sh", "-c", "sleep 30 & sleep 30"], "", {}, 1, None, p)
    assert out["exit"] is None and out["timed_out"] is True
    missing = command(rt, bid, ["no-such-command"], "", {}, 1, None, p)
    assert missing["exit"] == 127 and missing["timed_out"] is False   # ran and failed, as a shell says it


@pytest.mark.parametrize("runtime", DRIVERS)
def test_a_command_that_prints_without_end_keeps_only_its_tail(runtime, store, tmp_path):
    """Directive finding #10: the output is read as it comes and only the policy's ``output_bytes`` are kept, however
    much it prints (here about 200 MB); the answer says it was cut, and how much there was."""
    import resource
    rt = runtime(cfg_of(store, tmp_path))
    bid, p = up(rt, None, output_bytes=4096)
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    try:
        out = rt.exec(bid, ["sh", "-c", "yes 0123456789abcdef0123456789abcdef | head -c 200000000; echo; echo the-end"],
                      "", {}, 60, p)
    finally:
        rt.dispose(bid)
    assert out["exit"] == 0, out["stderr"]
    assert len(out["stdout"]["text"]) <= 4096 and out["stdout"]["text"].endswith("the-end\n")
    assert out["stdout"]["cut"] is True and out["stdout"]["bytes"] > 199_000_000
    assert resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before < 50_000


@needs_docker
def test_a_container_is_suspended_and_resumed_with_its_files(store, tmp_path):
    rt = ContainerRuntime(cfg_of(store, tmp_path))
    c, p = cid(), pol(ContainerRuntime)
    bid = rt.ensure(c, 0, None, p, True)["backend_id"]
    try:
        command(rt, bid, ["sh", "-c", "echo kept > k.txt"], "", {}, 20, None, p)
        rt.suspend(bid)
        assert rt.run_ended(bid, "run-0000000000000001") is True   # a stopped container runs nothing
        assert rt.ensure(c, 0, None, p, True) == {"backend_id": bid, "found": "resumed"}
        assert text(command(rt, bid, ["cat", "k.txt"], "", {}, 20, None, p)) == "kept\n"
    finally:
        rt.dispose(c)
    with pytest.raises(Unsupported):
        LocalRuntime(cfg_of(store, tmp_path)).suspend("x")


# ---- the attachment kinds (attachment.md §4.3) ------------------------------------------------------------------


def test_a_storage_that_is_not_the_attached_resource_is_not_attached(store, tmp_path_factory):
    for given in (None, '{"resource": "archive"}'):
        elsewhere = tmp_path_factory.mktemp("elsewhere")
        (elsewhere / "scope").mkdir()
        if given:
            (elsewhere / ".entelia-resource").write_text(given)
        rt = LocalRuntime({"sandbox_storage": {"r": str(elsewhere)}, "sandbox_root": str(elsewhere / "boxes")})
        with pytest.raises(NotAttachable, match="archive" if given else "unstamped") as e:
            up(rt, att(mode="r"))
        assert e.value.why == "identity"
    rt = LocalRuntime(cfg_of(store))
    bid, p = up(rt, att(prefix="/"))
    out = command(rt, bid, ["sh", "-c", "ls -A; echo x > .entelia-resource"], "", {}, 10, att(prefix="/"), p)
    assert ".entelia-resource" not in text(out).split() and out["changes"]["written"] == []
    assert (store / ".entelia-resource").read_text() == '{"resource": "r"}'


@pytest.mark.parametrize("attachment, why", [
    (att(resource="unknown"), "storage"),
    (att(kind="s3/v1"), "storage"),                  # r is a filesystem resource here
    (att(kind="nfs/v1"), "kind"),
    (att(prefix="/scope/out"), "confinement"),       # a link out of the resource
    (att(prefix="/u/.entelia"), "excluded"),
])
def test_an_attachment_that_cannot_be_used_is_refused_before_anything_runs(store, tmp_path_factory, attachment, why):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    os.symlink(elsewhere, store / "scope" / "out")
    rt = LocalRuntime(cfg_of(store))
    with pytest.raises(NotAttachable) as e:
        up(rt, attachment)
    assert e.value.why == why


def test_a_scope_over_the_policys_copy_bytes_is_not_attached(store):
    with pytest.raises(NotAttachable) as e:
        up(LocalRuntime(cfg_of(store)), att(), copy_bytes=3)
    assert e.value.why == "size"


def test_excluded_paths_follow_the_issuers_patterns_relative_to_the_resource_root():
    ex = A.Excluded(att(prefix="/u/alice", excluded=["/u/alice/secret/**", "**/.entelia", "/.entelia-resource"]))
    assert ex(".entelia/settings.json") and ex("notes/.entelia") and ex("secret/k") and ex("secret")
    assert not ex("notes/a.txt") and not ex("secretive.txt")
    root = A.Excluded(att(prefix="/"))
    assert root(".entelia-resource") and not root("u/.entelia-resource")


@needs_bwrap
def test_links_lead_nowhere(store):
    os.symlink(store / "outside.txt", store / "scope" / "link.txt")
    rt = BwrapRuntime(cfg_of(store))
    bid, p = up(rt, att(mode="r"))
    assert command(rt, bid, ["cat", "link.txt"], "", {}, 10, att(mode="r"), p)["exit"] != 0


def _scope(kind, request, tmp_path):
    """(cfg, attachment, read(rel), write(rel, text)) for a fresh scope on the filesystem or on S3."""
    if kind == "filesystem":
        base = tmp_path / "res" / "u" / "alice"
        base.mkdir(parents=True)
        (tmp_path / "res" / ".entelia-resource").write_text('{"resource": "users"}')
        cfg = {"sandbox_storage": {"users": str(tmp_path / "res")}}
        rd = lambda rel: (base / rel).read_text() if (base / rel).exists() else None  # noqa: E731
        wr = lambda rel, t: ((base / rel).parent.mkdir(parents=True, exist_ok=True), (base / rel).write_text(t))  # noqa: E731
    else:
        import hashlib
        from fixtures.minio import s3_storage
        m = request.getfixturevalue("minio")
        s3 = s3_storage(m["url"], root="rt-" + hashlib.sha256(request.node.name.encode()).hexdigest()[:10], stamp=True)
        cfg = {"sandbox_s3": s3.targets}
        rd = lambda rel: s3.read("users", "/", "/u/alice/" + rel)  # noqa: E731
        wr = lambda rel, t: s3.write("users", "/", "/u/alice/" + rel, t)  # noqa: E731
    return {**cfg, "sandbox_root": str(tmp_path / "sbx")}, att("/u/alice", kind=kind + "/v1", resource="users"), rd, wr


@pytest.mark.parametrize("storage", ["filesystem", "s3"])
@pytest.mark.parametrize("runtime", DRIVERS)
def test_a_runtime_keeps_its_files_and_writes_back_conditionally(runtime, storage, request, tmp_path):
    cfg, a, rd, wr = _scope(storage, request, tmp_path)
    wr("notes/a.txt", "a\n")
    rt = runtime(cfg)
    bid, p = up(rt, a)
    try:
        out = command(rt, bid, ["sh", "-c", "echo kept > tmp.txt; echo b >> notes/a.txt; echo new > notes/b.txt"], "", {}, 20, a, p)
        assert out["exit"] == 0, out
        assert out["changes"] == {"written": ["notes/a.txt", "notes/b.txt", "tmp.txt"], "deleted": [], "not_deleted": [],
                                  "conflicts": [], "pulled": [], "complete": True}
        assert rd("notes/a.txt") == "a\nb\n" and rd("notes/b.txt") == "new\n"
        wr("notes/c.txt", "from the workspace\n")
        out = command(rt, bid, ["sh", "-c", "cat tmp.txt notes/c.txt; rm notes/b.txt"], "", {}, 20, a, p)
        assert text(out) == "kept\nfrom the workspace\n" and out["changes"]["pulled"] == ["notes/c.txt"]
        if storage == "filesystem":
            assert out["changes"]["deleted"] == ["notes/b.txt"] and rd("notes/b.txt") is None
        else:  # the attachment says no conditional delete: reported, never made unconditionally
            assert out["changes"]["not_deleted"] == ["notes/b.txt"] and rd("notes/b.txt") == "new\n"
        wr("notes/a.txt", "workspace edit\n")
        out = command(rt, bid, ["sh", "-c", "cat a.txt; echo run edit > a.txt"], "notes", {}, 20, a, p)
        assert text(out) == "workspace edit\n" and rd("notes/a.txt") == "run edit\n"
        (rt.work(bid) / "notes" / "a.txt").write_text("runtime side\n")
        wr("notes/a.txt", "storage side\n")
        out = command(rt, bid, ["true"], "", {}, 20, a, p)
        assert out["changes"]["conflicts"] == ["notes/a.txt"] and rd("notes/a.txt") == "storage side\n"
        out = command(rt, bid, ["sh", "-c", "echo x > ro.txt"], "", {}, 20, {**a, "scope": {**a["scope"], "mode": "r"}}, p)
        assert out["changes"] is None and rd("ro.txt") is None   # read-only: never written back
    finally:
        rt.dispose(bid)


@pytest.mark.parametrize("storage", ["filesystem", "s3"])
def test_a_users_entelia_directory_is_no_part_of_what_a_command_gets_or_changes(storage, request, tmp_path):
    cfg, a, rd, wr = _scope(storage, request, tmp_path)
    log, settings = ".entelia/conversations/s/c/transcript/0-a.json", ".entelia/settings.json"
    for rel in (log, settings, "notes/a.txt"):
        wr(rel, "kept\n")
    rt = LocalRuntime(cfg)
    bid, p = up(rt, a)
    try:
        wr("notes/b.txt", "pulled\n")
        out = command(rt, bid, ["sh", "-c", "find . -type f | sort; mkdir -p .entelia; echo forged > .entelia/settings.json; echo n > notes/n.txt"],
                      "", {}, 20, a, p)
        assert text(out) == "./notes/a.txt\n./notes/b.txt\n", out
        assert out["changes"]["pulled"] == ["notes/b.txt"] and out["changes"]["written"] == ["notes/n.txt"]
        out = command(rt, bid, ["rm", "-r", ".entelia"], "", {}, 20, a, p)
        assert out["changes"]["written"] == out["changes"]["deleted"] == [] and rd(log) == rd(settings) == "kept\n"
    finally:
        rt.dispose(bid)


def test_a_lost_commands_changes_are_unwritten_until_the_next_command(store, monkeypatch):
    from entelia_sandbox import runtimes
    rt = LocalRuntime(cfg_of(store))
    a = att()
    bid, p = up(rt, a)
    assert rt.unwritten(bid, a) is False
    for line in ("echo new > g.txt", "echo c >> f.txt", "rm f.txt"):
        with monkeypatch.context() as m:
            def lost(*args, **kw):
                raise KeyboardInterrupt
            m.setattr(runtimes, "write_back", lost)  # the Worker dies right before it
            rt.exec(bid, ["sh", "-c", line], "", {}, 10, p)
            with pytest.raises(KeyboardInterrupt):
                rt.write_back(bid, a, None)
        assert rt.unwritten(bid, a) is True, line
        command(rt, bid, ["true"], "", {}, 10, a, p)
        assert rt.unwritten(bid, a) is False, line
    assert (store / "scope" / "g.txt").read_text() == "new\n" and not (store / "scope" / "f.txt").exists()


def test_a_write_back_is_not_written_before_the_storage_is_reached_and_unknown_after(store, monkeypatch):
    """sandbox.md change 6 at the backend: a storage that cannot be reached has had nothing written (``NotWritten``:
    the outcome known); a failure once writing began may have landed some (``Unknown``)."""
    rt = LocalRuntime(cfg_of(store))
    a = att()
    bid, p = up(rt, a)
    rt.exec(bid, ["sh", "-c", "echo x > new.txt"], "", {}, 10, p)
    with monkeypatch.context() as m:
        m.setattr(A.FsScope, "__init__", lambda *args, **kw: (_ for _ in ()).throw(OSError("storage not mounted")))
        with pytest.raises(NotWritten):
            rt.write_back(bid, a, None)
    with monkeypatch.context() as m:
        m.setattr(A.FsScope, "put_if", lambda *args, **kw: (_ for _ in ()).throw(OSError("disk gone")))
        with pytest.raises(Unknown):
            rt.write_back(bid, a, None)
    assert rt.write_back(bid, a, None)["written"] == ["new.txt"] and (store / "scope" / "new.txt").read_text() == "x\n"


@pytest.mark.parametrize("storage", ["filesystem", "s3"])
def test_a_write_between_the_compare_and_the_write_back_is_a_conflict_never_lost(storage, request, tmp_path, monkeypatch):
    """Directive F.2 #1: another writer's change that lands after the Sandbox compared the file and before it writes
    is never overwritten (filesystem: the lock; S3: If-Match)."""
    import threading
    cfg, a, rd, wr = _scope(storage, request, tmp_path)
    wr("notes/a.txt", "base\n")
    rt = LocalRuntime(cfg)
    bid, p = up(rt, a)
    cls = A.FsScope if storage == "filesystem" else A.S3Scope
    real = cls.__dict__["_current"]
    real = real.__func__ if isinstance(real, staticmethod) else real.__get__
    other: list = []

    def between(self, *args):
        got = real(*args) if storage == "filesystem" else real(self)(*args)
        if not other:
            if storage == "filesystem":  # a writer that keeps the kind's lock waits for the Sandbox's write
                def write():
                    sc = A.FsScope(cfg, a)
                    sc.put_if("notes/a.txt", {A.digest(b"base\n"), A.digest(b"sandbox\n")}, b"workspace\n")
                t = threading.Thread(target=write)
                t.start()
                other.append(t)
                t.join(0.5)
                assert t.is_alive()
            else:
                wr("notes/a.txt", "workspace\n")
                other.append(None)
        return got
    monkeypatch.setattr(cls, "_current", between)
    out = command(rt, bid, ["sh", "-c", "echo sandbox > notes/a.txt"], "", {}, 10, a, p)
    if storage == "filesystem":
        other[0].join(5)
        assert out["changes"]["written"] == ["notes/a.txt"] and rd("notes/a.txt") == "workspace\n"
    else:
        assert out["changes"]["conflicts"] == ["notes/a.txt"] and rd("notes/a.txt") == "workspace\n"
    rt.dispose(bid)


@pytest.mark.parametrize("storage", ["filesystem", "s3"])
def test_a_lost_sync_is_finished_by_the_next_activation_and_never_overwrites_another_writer(storage, request, tmp_path, monkeypatch):
    """sandbox.md change 5: a Worker lost during a write-back, another writer changing one of the files in between; the
    next write-back writes the rest, keeps the other writer's change (a conflict), and says it complete."""
    cfg, a, rd, wr = _scope(storage, request, tmp_path)
    for n in ("a", "b", "c"):
        wr(f"{n}.txt", "base\n")
    rt = LocalRuntime(cfg)
    bid, p = up(rt, a)
    rt.launch(bid, "run-00000000000000a1", ["sh", "-c", "for n in a b c; do echo cmd > $n.txt; done"], "", {}, 30, p)
    until = time.monotonic() + 30
    while rt.alive(bid, "run-00000000000000a1") and time.monotonic() < until:
        time.sleep(0.05)
    assert rt.poll(bid, "run-00000000000000a1")["status"] == "exited"
    cls = A.FsScope if storage == "filesystem" else A.S3Scope
    real, done = cls.put_if, []

    def dies_after_one(self, rel, allowed, data, tag=None):
        if done:
            raise KeyboardInterrupt                 # the Worker is lost here
        done.append(rel)
        return real(self, rel, allowed, data, tag)
    with monkeypatch.context() as m:
        m.setattr(cls, "put_if", dies_after_one)
        with pytest.raises(KeyboardInterrupt):
            rt.write_back(bid, a, "c1")
    assert rd("a.txt") == "cmd\n" and rd("b.txt") == rd("c.txt") == "base\n"
    wr("b.txt", "another writer\n")
    got = rt.write_back(bid, a, "c1")
    assert rd("a.txt") == rd("c.txt") == "cmd\n" and rd("b.txt") == "another writer\n"
    assert got["conflicts"] == ["b.txt"] and got["complete"] is True
    rt.dispose(bid)


# ---- background runs ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("runtime", DRIVERS)
def test_a_background_run_is_observed_written_back_and_cancelled(runtime, request, tmp_path):
    cfg, a, rd, wr = _scope("filesystem", request, tmp_path)
    rt = runtime(cfg)
    bid, p = up(rt, a)
    poll = lambda run: rt.poll(bid, run)  # noqa: E731
    try:
        assert rt.launch(bid, "run-0000000000000001", ["sh", "-c", "sleep 1; echo made > out.txt; echo hi"], "", {}, 60, p)
        assert not rt.launch(bid, "run-0000000000000001", ["sh", "-c", "echo twice > twice.txt"], "", {}, 60, p)
        assert poll("run-0000000000000001")["status"] == "running"
        until = time.monotonic() + 30
        while (got := poll("run-0000000000000001"))["status"] == "running" and time.monotonic() < until:
            time.sleep(0.2)
        assert got["status"] == "exited" and got["exit"] == 0 and got["stdout"]["text"].strip() == "hi", got
        assert "changes" not in got and rd("out.txt") is None                 # a poll writes nothing back
        assert rt.write_back(bid, a, None)["written"] == ["out.txt"] and rd("out.txt") == "made\n"
        assert poll("run-0000000000000001") == got and rd("twice.txt") is None
        rt.launch(bid, "run-0000000000000002", ["sh", "-c", "echo started > s.txt; sleep 30; echo never > n.txt"], "", {}, 60, p)
        until = time.monotonic() + 30
        while not (rt.work(bid) / "s.txt").exists() and time.monotonic() < until:
            time.sleep(0.1)
        assert rt.cancel(bid, "run-0000000000000002") is True
        until = time.monotonic() + 30
        while (got := poll("run-0000000000000002"))["status"] == "running" and time.monotonic() < until:
            time.sleep(0.2)
        rt.write_back(bid, a, None)
        assert got["status"] == "cancelled" and rd("s.txt") == "started\n"
        time.sleep(1)
        assert not (rt.work(bid) / "n.txt").exists() and rt.cancel(bid, "run-0000000000000002") is False
        with pytest.raises(UnknownRun):
            poll("run-0000000000000099")
    finally:
        rt.dispose(bid)


@pytest.mark.parametrize("runtime", DRIVERS)
def test_disposing_a_runtime_ends_its_started_runs(runtime, request, tmp_path):
    cfg, a, _, _ = _scope("filesystem", request, tmp_path)
    rt = runtime(cfg)
    bid, p = up(rt, a)
    rt.launch(bid, "run-00000000000000d1", ["sh", "-c", "echo up > up.txt; sleep 30"], "", {}, 60, p)
    until = time.monotonic() + 30
    while not (rt.work(bid) / "up.txt").exists() and time.monotonic() < until:
        time.sleep(0.1)
    import json
    pid = json.loads((rt._run_dir(bid, "run-00000000000000d1") / "identity").read_text())["pid"]
    assert rt.dispose(bid)["home"] == "deleted"
    until = time.monotonic() + 10
    while time.monotonic() < until:
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError(f"the run's process group {pid} outlived the disposal")


@needs_bwrap
def test_bwrap_proves_a_background_run_ended_once_its_waiter_is_gone(request, tmp_path):
    cfg, a, _, _ = _scope("filesystem", request, tmp_path)
    rt = BwrapRuntime(cfg)
    bid, p = up(rt, a)
    rt.launch(bid, "run-00000000000000b1", ["sleep", "30"], "", {}, 60, p)
    assert rt.run_ended(bid, "run-00000000000000b1") is False
    rt.cancel(bid, "run-00000000000000b1")
    until = time.monotonic() + 10
    while rt.run_ended(bid, "run-00000000000000b1") is not True and time.monotonic() < until:
        time.sleep(0.1)
    assert rt.run_ended(bid, "run-00000000000000b1") is True
    assert LocalRuntime(cfg).run_ended(bid, "run-00000000000000b1") is None   # never provable without isolation
    rt.dispose(bid)


def test_a_reused_pid_is_never_taken_for_the_run(request, tmp_path):
    import json
    cfg, a, _, _ = _scope("filesystem", request, tmp_path)
    rt = LocalRuntime(cfg)
    bid, p = up(rt, a)
    run = "run-00000000000000e1"
    rt.launch(bid, run, ["sleep", "30"], "", {}, 60, p)
    d = rt._run_dir(bid, run)
    assert rt.poll(bid, run) == {"status": "running"}
    rt.cancel(bid, run)
    time.sleep(0.5)
    other = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        (d / "cancelled").unlink()
        known = json.loads((d / "identity").read_text())
        (d / "identity").write_text(json.dumps({"pid": other.pid, "id": known["id"]}))
        assert rt.poll(bid, run) == {"status": "lost"}
        assert rt.cancel(bid, run) is False
        time.sleep(0.2)
        assert other.poll() is None  # untouched
    finally:
        other.kill()
        other.wait()
        rt.dispose(bid)


def test_finished_runs_beyond_the_kept_number_lose_their_directory(store, tmp_path):
    rt = LocalRuntime(cfg_of(store, tmp_path))
    rt.RUNS_KEPT = 2
    bid, p = up(rt, None)
    runs = [f"run-{i:016x}" for i in range(4)]
    assert rt.launch(bid, "run-00000000000000ff", ["sleep", "30"], "", {}, 60, p)
    for r in runs:
        assert rt.launch(bid, r, ["true"], "", {}, 60, p)
        until = time.monotonic() + 10
        while rt.poll(bid, r).get("status") == "running" and time.monotonic() < until:
            time.sleep(0.05)
        got = rt.poll(bid, r)
        assert got["status"] == "exited"
        rt.keep_result(bid, r, got)                   # synced by the Sandbox: now it counts as finished
    assert rt.launch(bid, "run-0000000000000010", ["true"], "", {}, 60, p)
    kept = sorted(x.name for x in (rt._reach(bid) / "runs").iterdir())
    assert kept == ["run-0000000000000002", "run-0000000000000003", "run-0000000000000010", "run-00000000000000ff"], kept
    with pytest.raises(UnknownRun):
        rt.poll(bid, "run-0000000000000000")
    rt.cancel(bid, "run-00000000000000ff")
    rt.dispose(bid)


@needs_docker
def test_a_container_of_another_deployment_with_the_same_runtime_id_is_never_taken(store, tmp_path):
    rid = "sbx-" + "0" * 20
    stale = f"entelia-sbx-{rid}"
    subprocess.run(["docker", "rm", "-f", stale], capture_output=True)
    gone = tmp_path / "gone"
    gone.mkdir()
    subprocess.run(["docker", "run", "-d", "--name", stale, "-v", f"{gone}:/work", "alpine:3", "sleep", "600"],
                   capture_output=True, check=True)
    gone.rmdir()
    try:
        rt = ContainerRuntime(cfg_of(store, tmp_path))
        p = pol(ContainerRuntime)
        bid = rt.ensure(rid, 0, att(mode="r"), p, True)["backend_id"]
        assert rt.name(rid) != stale
        out = command(rt, bid, ["sh", "-c", "pwd && ls"], "", {}, 20, att(mode="r"), p)
        assert out["exit"] == 0 and text(out).startswith("/work"), out
        rt.dispose(rid)
    finally:
        subprocess.run(["docker", "rm", "-f", stale], capture_output=True)


@pytest.mark.parametrize("storage", ["filesystem", "s3"])
def test_a_command_that_outlives_its_activation_writes_nothing_back(storage, request, tmp_path, monkeypatch):
    cfg, a, rd, wr = _scope(storage, request, tmp_path)
    wr("notes/a.txt", "a\n")
    rt = LocalRuntime(cfg)
    bid, p = up(rt, a)

    class Activation:
        ended, lease_ms, lease_left_ms = False, 3000, 3000
    act = Activation()
    monkeypatch.setattr(activation, "current", lambda: act)
    real = rt.run_in

    def run_then_end(*args, **kw):
        out = real(*args, **kw)
        act.ended = True
        return out
    monkeypatch.setattr(rt, "run_in", run_then_end)
    with pytest.raises(activation.ActivationOver):
        command(rt, bid, ["sh", "-c", "echo stale >> notes/a.txt; echo new > notes/b.txt"], "", {}, 10, a, p)
    assert rd("notes/a.txt") == "a\n" and rd("notes/b.txt") is None
    assert (rt.work(bid) / "notes" / "b.txt").read_text() == "new\n"


@pytest.mark.parametrize("runtime", [LocalRuntime, pytest.param(BwrapRuntime, marks=needs_bwrap)])
def test_a_scope_on_s3_is_copied_in_and_nothing_else(minio, runtime, tmp_path):
    from fixtures.minio import s3_storage
    s3 = s3_storage(minio["url"], root="sandbox-" + runtime.__name__, stamp=True)
    s3.write("users", "/", "/u/alice/notes/f.txt", "a\nb\n")
    s3.write("users", "/", "/u/alice/top.txt", "t")
    s3.write("users", "/", "/u/bob/secret.txt", "bob's")
    rt = runtime({"sandbox_s3": s3.targets, "sandbox_root": str(tmp_path / "sbx")})
    a = att("/u/alice", mode="r", kind="s3/v1", resource="users")
    bid, p = up(rt, a)
    out = command(rt, bid, ["sh", "-c", "find . -type f | sort; cat notes/f.txt"], "", {}, 20, a, p)
    assert out["exit"] == 0, out
    assert text(out).split() == ["./notes/f.txt", "./top.txt", "a", "b"]
    with pytest.raises(NotAttachable):
        up(rt, a, copy_bytes=3)
    rt.dispose(bid)


# ---- dispose: absence observed, two facts (sandbox.md change 10) --------------------------------------------------------


FAKE_CLI = """#!/bin/sh
# A Docker-compatible CLI whose every answer the test chooses: the file `mode` beside it.
dir=$(dirname "$0")
echo "$*" >> "$dir/calls"
mode=$(cat "$dir/mode")
case "$mode" in
  absent)  case "$1" in rm) echo "$3"; exit 0;; *) echo "Error: No such container: $3" >&2; exit 1;; esac;;
  refuse)  case "$1" in rm) echo "Error response from daemon: permission denied" >&2; exit 1;;
           *) echo '[{"Id": "x", "State": {"Running": true}}]'; exit 0;; esac;;
  down)    echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?" >&2; exit 1;;
  hang)    sleep 30;;
  late)    echo absent > "$dir/mode"; sleep 30;;
esac
"""


@pytest.fixture
def fake_docker(tmp_path):
    """(set_mode(mode), calls(), cfg) of a ContainerRuntime on the fake CLI, a 1 s CLI time limit."""
    d = tmp_path / "cli"
    d.mkdir()
    (d / "docker").write_text(FAKE_CLI)
    (d / "docker").chmod(0o755)
    (d / "mode").write_text("absent")
    cfg = {"sandbox_root": str(tmp_path / "boxes"), "sandbox_container_cli": str(d / "docker"), "sandbox_cli_timeout_s": 1}

    def calls() -> list[str]:
        return (d / "calls").read_text().splitlines() if (d / "calls").exists() else []
    return (lambda mode: (d / "mode").write_text(mode)), calls, cfg


def homed(cfg: dict) -> tuple[str, "os.PathLike"]:
    """A runtime home as ``ensure`` leaves it (made by the local driver: the same layout)."""
    rt, c = LocalRuntime(cfg), cid()
    rt.ensure(c, 0, None, pol(LocalRuntime), True)
    return c, rt._home(c)


def test_container_dispose_returns_only_after_inspect_says_no_such_container(fake_docker):
    mode, calls, cfg = fake_docker
    c, home = homed(cfg)
    rt = ContainerRuntime(cfg)
    got = rt.dispose(c)
    assert got == {"processes": "ended", "home": "deleted", "data": None} and not home.exists()
    assert [x.split()[0:2] for x in calls()] == [["rm", "-f"], ["container", "inspect"]]


def test_docker_refusing_rm_keeps_the_home_and_raises_unknown(fake_docker):
    """The CLI half of sandbox.md's ``test_docker_refusing_rm_keeps_the_home_and_answers_uncertain``."""
    mode, calls, cfg = fake_docker
    c, home = homed(cfg)
    mode("refuse")
    with pytest.raises(Unknown):
        ContainerRuntime(cfg).dispose(c)
    assert home.exists()


def test_container_dispose_with_the_daemon_down_raises_unknown_and_keeps_the_home(fake_docker):
    mode, calls, cfg = fake_docker
    c, home = homed(cfg)
    mode("down")
    with pytest.raises(Unknown):
        ContainerRuntime(cfg).dispose(c)
    assert home.exists() and (home / "work").is_dir()


def test_a_hanging_container_cli_raises_unknown(fake_docker):
    mode, calls, cfg = fake_docker
    c, home = homed(cfg)
    mode("hang")
    started = time.monotonic()
    with pytest.raises(Unknown):
        ContainerRuntime(cfg).dispose(c)
    assert time.monotonic() - started < 10 and home.exists()


def test_a_late_container_removal_is_observed_by_the_next_dispose(fake_docker):
    mode, calls, cfg = fake_docker
    c, home = homed(cfg)
    mode("late")                                      # rm answers nothing in time, yet the container goes
    with pytest.raises(Unknown):
        ContainerRuntime(cfg).dispose(c)
    assert home.exists()
    assert ContainerRuntime(cfg).dispose(c)["processes"] == "ended" and not home.exists()


def test_local_dispose_never_claims_processes_ended(store, tmp_path):
    rt = LocalRuntime(cfg_of(store, tmp_path))
    bid, p = up(rt, None)
    rt.exec(bid, ["true"], "", {}, 10, p)
    got = rt.dispose(bid, False, ["c1"])
    assert got["processes"] == "unconfirmed" and got["home"] == "deleted"


@needs_bwrap
def test_bwrap_dispose_reports_processes_ended_only_when_proven(store, tmp_path, monkeypatch):
    rt = BwrapRuntime(cfg_of(store, tmp_path))
    bid, p = up(rt, None)
    rt.exec(bid, ["true"], "", {}, 10, p)
    assert rt.dispose(bid, False, ["c-none-alive"])["processes"] == "ended"     # no bwrap of it left
    bid, p = up(rt, None)
    monkeypatch.setattr(rt, "ended", lambda b, call_id: None)              # one bwrap it may not look at
    assert rt.dispose(bid, False, ["c2"])["processes"] == "unconfirmed"


def test_home_and_processes_are_reported_apart(store, tmp_path, monkeypatch):
    rt = LocalRuntime(cfg_of(store, tmp_path))
    bid, p = up(rt, None)
    monkeypatch.setattr(rt, "proven", lambda c, calls: "ended")
    real = shutil.rmtree
    monkeypatch.setattr(shutil, "rmtree", lambda path, ignore_errors=False: None)   # the home cannot be removed
    got = rt.dispose(bid)
    assert got["processes"] == "ended" and got["home"] is None
    monkeypatch.setattr(shutil, "rmtree", real)
    monkeypatch.setattr(rt, "proven", lambda c, calls: "unconfirmed")
    got = rt.dispose(bid)
    assert got["processes"] == "unconfirmed" and got["home"] == "deleted"


def test_kept_data_survives_a_later_ensure(store, tmp_path):
    rt = LocalRuntime(cfg_of(store, tmp_path))
    c, p = cid(), pol(LocalRuntime)
    bid = rt.ensure(c, 0, None, p, True)["backend_id"]
    rt.exec(bid, ["sh", "-c", "echo mine > data.txt"], "", {}, 10, p)
    got = rt.dispose(c, True)
    assert got["home"] == "kept" and got["data"].endswith(f"{c}-g0")
    again = rt.ensure(c, 1, None, p, True)
    assert again["found"] == "created"
    rt.dispose(c)                                     # a later disposal of the next generation leaves it too
    assert (tmp_path / "boxes" / "kept" / f"{c}-g0" / "data.txt").read_text() == "mine\n"
