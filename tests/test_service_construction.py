"""Model (the class of effect is its driver's word), MCP (the server's, configured) and Auth (ends bound by the
service; credentials under the binding), each in one process without a server. The Agent: ``test_agent.py``."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from entelia import initialization
from entelia.initialization import InitError
from entelia.testing.system import Crash
from entelia_auth import Auth, AuthState, Bound
from entelia_mcp import Bound as McpBound, Limits, Mcp, McpState
from entelia_mcp.backend import Unresolvable
from entelia_model import Model, ModelState, targets
from entelia_model.protocol import result
from entelia_std import credentials, effects, runtime
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from inprocess import Bench, judged

INFER = {"op": "infer", "messages": [{"role": "user", "text": "hi"}]}


# ---- Model ------------------------------------------------------------------------------------------------


class Driver:
    """One that says nothing of what a request sent again may do."""
    sent: list = []

    def __init__(self, cfg, conn) -> None:
        pass

    def infer(self, model, request):
        self.sent.append(effects.current_call_id())
        if request["messages"][0]["text"] == "dies":
            raise OSError("the connection broke")
        return result("said")


class ReadDriver(Driver):
    effect = "read"


class ActingDriver(Driver):
    effect = "nonrepeatable"


class DedupDriver(Driver):
    effect = "deduplicated"
    dedup = {"ttl_ms": 60_000, "equal": "the key and the body; another body is refused", "failed": "it may have run; the key returns its first result"}


class VagueDriver(Driver):
    effect = "deduplicated"
    dedup = {"ttl_ms": 60_000, "equal": "the key"}  # not what a failed answer means


DRIVERS = {"read": "ReadDriver", "acting": "ActingDriver", "dedup": "DedupDriver", "vague": "VagueDriver"}


@pytest.fixture
def drivers(effect_ledger):
    Driver.sent.clear()
    cfg = {**effect_ledger, "model_drivers": {n: f"{__name__}:{c}" for n, c in DRIVERS.items()},
           "model_services": {"plain": {}, "agentic": {"effect": "nonrepeatable"}}}
    runtime.configure(cfg)
    yield cfg
    runtime.configure({})


def model(driver: str = "read", **target) -> Bench:
    return Bench(Model, lambda own: ModelState(target={"driver": driver, **target}))


def test_a_model_is_asked_in_the_commit_that_reads_the_request_and_answers_again_from_the_record(drivers):
    b = model()
    assert b.ask("a", (1, INFER)) == {1: P.ok(result("said"))} and len(b.commits) == 1
    assert b.ask("a", (1, INFER)) == {1: P.ok(result("said"))} and Driver.sent == [None]
    judged(b.s)
    assert b.ask("a", (1, {**INFER, "system": "other"})) == {1: P.refused("conflict")}


def test_a_bad_request_needs_no_backend(drivers, monkeypatch):
    b = model()
    monkeypatch.setattr(ReadDriver, "infer", lambda *a: pytest.fail("asked"))
    assert P.outcome(b.ask("a", (1, {"op": "infer"}))[1]) == "refused"


def test_the_drivers_word_decides_what_a_crash_means(drivers):
    """Read: sent again. Deduplicated: again, under the same key. Nonrepeatable: ``uncertain``, never again."""
    for driver, effect in (("read", "read"), ("dedup", "deduplicated"), ("acting", "nonrepeatable"), ("vague", "nonrepeatable")):
        Driver.sent.clear()
        b = model(driver)
        b.send("a", (1, {**INFER, "system": driver}))
        real = b.s.apply
        if effect != "nonrepeatable":
            def lost(act, steps, after, inputs):  # the Worker dies after the request, before its commit
                b.s.apply = real
                raise Crash()
            b.s.apply = lost
        else:
            b.s.crash_at = len(b.s.journal) + 1  # right after its intent
        with pytest.raises(Crash):
            b.s.run()
        [out] = b.ask("a").values()
        assert b.state.effect == effect
        if effect == "nonrepeatable":
            assert P.outcome(out) == "uncertain" and Driver.sent == [], driver
        else:
            assert "ok" in out and len(Driver.sent) == 2 and Driver.sent[0] == Driver.sent[1]
            assert (Driver.sent[0] is None) == (effect == "read")


def test_the_class_is_never_loosened(drivers):
    """What was promised when the executor was made, or for any call since, holds on every Worker."""
    b = model("acting")
    b.ask("a", (1, INFER))
    runtime.configure({**drivers, "model_drivers": {**drivers["model_drivers"], "acting": f"{__name__}:ReadDriver"}})  # a later version says more
    b.ask("a", (2, INFER))
    assert b.state.effect == "nonrepeatable"
    assert [k for k, _ in b.kept()] and all(k.call_id for k in b.state.record)
    asked = Bench(Model, lambda own: ModelState(target={"driver": "read"}, effect="idempotent"))  # its creator asked for more
    asked.ask("a", (1, INFER))
    assert asked.state.effect == "idempotent"
    with pytest.raises(InitError):
        initialization.build(Model.descriptor(), {"effect": "harmless"})


def test_an_operator_may_only_make_a_service_stricter(drivers):
    assert targets.promise({"driver": "read", "service": "agentic"}, drivers).effect == "nonrepeatable"
    assert targets.promise({"driver": "read", "service": "plain"}, drivers).effect == "read"
    drivers["model_services"]["agentic"]["effect"] = "read"
    assert targets.promise({"driver": "acting", "service": "agentic"}, drivers).effect == "nonrepeatable"
    assert targets.promise({"driver": "dedup"}, drivers) == targets.Promise("deduplicated", 60_000)
    assert targets.promise({"driver": "vague"}, drivers) == targets.Promise("nonrepeatable")


def test_a_driver_that_says_nothing_is_not_loaded(drivers):
    drivers["model_drivers"]["silent"] = f"{__name__}:Driver"
    with pytest.raises(targets.Unresolvable, match="does not say"):
        Model().check_worker(SimpleNamespace(cfg=drivers))  # as a Worker starts
    b = model("silent")
    b.send("a", (1, INFER))
    with pytest.raises(targets.Unresolvable):
        b.s.run()
    assert b.commits == [] and Driver.sent == []


def test_every_driver_of_the_package_says_what_it_promises():
    assert {targets.promise({"driver": d}, {}).effect for d in targets.DRIVERS} == {"read"}


def test_a_request_that_may_have_acted_and_failed_is_uncertain(drivers):
    b = model("acting")
    [out] = b.ask("a", (1, {"op": "infer", "messages": [{"role": "user", "text": "dies"}]})).values()
    assert P.uncertain_call(out) and len(Driver.sent) == 1
    row = Ledger(drivers["effect_ledger"], drivers["system_namespace"]).row(P.uncertain_call(out))
    assert row["req"]["shown"] == {"op": "infer"}  # no conversation in the ledger


# ---- MCP: the configured effect class ---------------------------------------------------------------------

CALL = {"op": "invoke", "operation": "word_stats", "input": {"text": "a b"}, "cred": "cred-x"}


def mcp(effect: str | None = None) -> Bench:
    """Its creator named end ``a`` (mcp.md §3: ends are bound by default)."""
    return Bench(Mcp, lambda own: McpState(server="tools", narrowed=[McpBound(own.a)], limits=Limits(dedup_ttl_ms=60_000),
                                           **({"effect": effect} if effect else {})))


def test_mcp_is_nonrepeatable_unless_configured(monkeypatch, effect_ledger):
    runtime.configure({**effect_ledger, "mcp_servers": {"tools": {"command": ["true"]}}})
    monkeypatch.setattr(Mcp, "invoke", lambda self, s, job: P.ok({"content": [{"type": "text", "text": "2"}], "error": False}))
    for effect, commits in ((None, 2), ("deduplicated", 1), ("read", 1)):
        b = mcp(effect)
        assert "ok" in b.ask("a", (commits, {**CALL, "input": {"e": effect}}))[commits] and len(b.commits) == commits
        judged(b.s)


def test_an_unreachable_mcp_server_is_never_intended_nor_answered():
    """No fallback (production.md C4): a server this Worker does not configure stops the computation."""
    runtime.configure({})
    b = mcp()
    b.send("a", (1, CALL))
    with pytest.raises(Unresolvable):
        b.s.run()
    assert b.commits == []


def test_mcp_descriptor_refuses_an_unknown_class():
    d = Mcp.descriptor()
    assert d["params"]["effect"]["enum"] == ["read", "idempotent", "deduplicated", "nonrepeatable"]
    initialization.build(d, {"server": "s", "effect": "deduplicated"})
    with pytest.raises(InitError):
        initialization.build(d, {"server": "s", "effect": "whatever"})


def test_an_mcp_server_takes_references_of_its_named_trust_domain_only(monkeypatch, tmp_path, effect_ledger):
    """The consuming side of gate 34: an MCP server's calls resolve references in the trust domain
    its connection names; one from another domain is ``bad_credential``, sent nowhere; a domain the
    Worker does not have makes the server unresolvable."""
    import entelia_mcp.client
    (tmp_path / "s.json").write_text(json.dumps({"mcp": "the-secret"}))
    corp = {"credential_issuer": "https://corp.example", "vault_dir": str(tmp_path / "v"),
            "resource_secrets_file": str(tmp_path / "s.json")}
    lab = {**corp, "credential_issuer": "https://lab.example"}
    sent = []

    class Client:
        def session(self, server, msgs, secret):
            sent.append(secret)
            return [{"result": {"content": [{"type": "text", "text": "done"}]}}]
    monkeypatch.setattr(entelia_mcp.client, "StdioClient", lambda cfg: Client())
    cfg = {**effect_ledger, "trust_domains": {"corp": corp, "lab": lab}, "mcp_servers": {"tools": {"trust_domain": "corp"}}}
    runtime.configure(cfg)
    good, other = credentials.issue("mcp", "alice", corp), credentials.issue("mcp", "alice", lab)
    b = mcp()
    assert b.ask("a", (1, {**CALL, "cred": good}), (2, {**CALL, "cred": other})) == \
        {1: P.ok({"content": [{"type": "text", "text": "done"}], "error": False}), 2: P.refused("bad_credential")}
    assert sent == ["the-secret"]
    cfg["mcp_servers"]["tools"]["trust_domain"] = "elsewhere"
    b.send("a", (3, {**CALL, "cred": good}))
    with pytest.raises(Unresolvable):
        b.s.run()


# ---- Auth -------------------------------------------------------------------------------------------------


@pytest.fixture
def issued(monkeypatch, effect_ledger):
    from entelia_auth import authz
    monkeypatch.setattr(authz, "allow", lambda p, a, cfg=None: p == "alice")
    monkeypatch.setattr(credentials, "issue", lambda resource, principal, cfg=None: f"cred-{principal}-{resource}")


def auth(**kw) -> Bench:
    return Bench(Auth, lambda own: AuthState(admins=[own.a], **kw))


def session(b: Bench, principal: str = "alice", key: int = 1):
    """The end a ``session`` for ``principal`` gives."""
    return P.ep(P.ok_end(b.ask("a", (key, {"op": "session", "principal": principal}))[key]))


def acquire(resource: str) -> dict:
    return {"op": "acquireCredential", "resource": resource}


def test_auth_binds_ends_only_through_admins_and_bound_ends(issued):
    b = auth()
    assert b.ask("b", (1, {"op": "session", "principal": "mallory"}), (2, {"op": "derive"}), (3, acquire("mcp"))) == \
        {1: P.refused("not_allowed"), 2: P.refused("not_allowed"), 3: P.refused("unbound")}
    mine = session(b)
    assert b.state.bound == [Bound(mine.dual, "alice")]  # the caller has the other end
    assert b.ask(mine, (1, acquire("mcp"))) == {1: P.ok({"cred": "cred-alice-mcp"})}
    assert b.ask("a", (2, acquire("mcp"))) == {2: P.refused("unbound")}  # the admin end is not bound
    bobs = session(b, "bob", 3)
    assert b.ask(bobs, (1, acquire("mcp"))) == {1: P.refused("denied")}
    b.give_back(mine)
    assert b.state.bound == [Bound(bobs.dual, "bob")]  # a binding goes with its channel


def test_a_derived_end_is_restricted_to_at_most_its_parents_resources(issued):
    """B5 (agent.md §5.7): an end of the same principal, for those resources only."""
    b = auth()
    top = session(b)

    def derive(end, key, resources):
        return b.ask(end, (key, {"op": "derive", "resources": resources}))[key]
    child = P.ep(P.ok_end(derive(top, 2, ["mcp", "web"])))
    assert b.ask(child, (1, acquire("mcp")), (2, acquire("mail"))) == {1: P.ok({"cred": "cred-alice-mcp"}), 2: P.refused("denied")}
    less = P.ep(P.ok_end(derive(child, 3, ["web", "mail"])))  # never widened
    assert next(k for k in b.state.bound if k.end == less.dual).resources == ["web"]
    assert derive(child, 4, "mcp") == P.refused("bad_request")
    assert b.ask(top, (3, acquire("mail"))) == {3: P.ok({"cred": "cred-alice-mail"})}  # the parent's own is unchanged


def test_two_auth_executors_of_different_trust_domains_never_share_a_credential(tmp_path, effect_ledger):
    """Gate 34–35 (M2-E: per-executor trust domains, issuer-bound references). One Worker, two Auth
    executors: ``corp`` and ``lab``, each with its own issuer, policy and credential store, and a
    third domain ``lab-shared`` that keeps its grants in ``corp``'s very store. Each issues only
    under its own policy; a reference resolves only where its own issuer is trusted, store shared
    or not; an executor naming a domain the Worker does not have is never answered."""
    def domain(name, store, allowed):
        (tmp_path / f"{name}-secrets.json").write_text(json.dumps({"mcp": f"{name}-secret"}))
        return {"credential_issuer": f"https://{name}.example", "vault_dir": str(tmp_path / store),
                "resource_secrets_file": str(tmp_path / f"{name}-secrets.json"),
                "policy": {"allow": {p: ["credential:mcp"] for p in allowed}}}
    at = {"corp": domain("corp", "corp-vault", ["alice"]), "lab": domain("lab", "lab-vault", ["alice", "bob"]),
          "lab-shared": domain("lab", "corp-vault", ["alice", "bob"])}
    runtime.configure({"trust_domains": at, **effect_ledger})
    try:
        def get(name, principal):
            b = auth(domain=name)
            return b.ask(session(b, principal), (1, acquire("mcp")))[1]
        assert get("lab", "bob")["ok"]["cred"].startswith("cred-")
        assert get("corp", "bob") == P.refused("denied")  # corp's policy, not lab's
        corp, lab, shared = (get(d, "alice")["ok"]["cred"] for d in ("corp", "lab", "lab-shared"))
        assert credentials.resolve(corp, "mcp", at["corp"]) == "corp-secret"
        assert credentials.resolve(lab, "mcp", at["lab"]) == "lab-secret"
        assert credentials.resolve(corp, "mcp", at["lab"]) is None  # another store
        assert credentials.resolve(lab, "mcp", at["corp"]) is None
        assert (tmp_path / "corp-vault" / shared).exists()  # the same store as corp's ...
        assert credentials.resolve(shared, "mcp", at["corp"]) is None  # ... and another issuer: refused
        assert credentials.resolve(corp, "mcp", at["lab-shared"]) is None
        assert credentials.resolve(shared, "mcp", at["lab-shared"]) == "lab-secret"
        with pytest.raises(credentials.UnknownDomain):
            get("elsewhere", "alice")
    finally:
        runtime.configure({})
