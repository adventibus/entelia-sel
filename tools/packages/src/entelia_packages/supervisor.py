"""The package supervisor (proposals/package-switch.md revision 2, C1–C6; production.md §8.6).

It keeps the Engine's set of enabled Worker credentials equal to what the Configurator's committed
lock hosts (C1), drives version switches through their committed phases (C2), propagates the
withdrawal policy to every managed provider (C3: a provider counts as acknowledged only when it answers
``complete: true``, provider.md D3), relays every lock change of the types to Root's ``approve`` (registry.md
§4.6a, D2), uninstalls, reports unhostable executors and
purges artifacts only inside a verified quiesced boundary (C4), and reconciles after a restore or a
disaster recovery with new credentials only (C5). It holds no state of its own that matters: every
decision is read back from the Configurator and the Engine, so a crashed run is simply run again.

This is SEL's package lifecycle, not the package standard's: installing and hosting a package needs no SEL
(``entelia.host``, entelia ``worker-package.md`` §11, with the rules of ``entelia.artifacts``). What this supervisor
adds is SEL's: the lock the Configurator commits, switches by its phases, and the withdrawal policy of SEL's
providers. Without a Configurator it refuses (``no Configurator``); a system without SEL uses ``entelia.host``.

**Credentials** (C1). One per ``(package, version, digest)``, named
``pkg-<package>@<version>@<digest8>@<epoch>`` (``/`` written ``.``; ``<epoch>`` random, so a name is
never used twice) with the package's program types as its classes. Its token is generated here,
written to ``<home>/tokens/<name>.token`` before the Engine learns its digest, and handed to the
deployment as ``<home>/handoff/<package>.json`` ``{package, version, digest, credential,
token_file, worker}`` (``worker``: the Worker name, or a prefix ``<worker>/…``, E-10's rule). A
disabled credential is never enabled again: re-hosting always adds a new one.

**Switch** (C2), per phase, idempotent:

- ``prepared``: the Configurator committed ``prepare`` at the generation read here. Nothing is
  issued.
- ``fencing``: the lock hosts ``to``. Every other credential of the package is disabled (its rights
  revoked in the same Engine transaction) and the Engine's list is read back. Only then is ``to``'s
  credential issued and handed off, and ``activating`` committed with that list as evidence.
  Between the ``fencing`` commit and the ``activating`` commit nothing of the Configurator is
  needed, so a switch of the Configurator's own package resumes on its new Workers.
- ``activating`` → ``active``: the issued credential is checked (reissued if its token was lost),
  then ``active`` is committed. A switch completes whether or not an executor of the package exists.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import shutil
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

import yaml

from entelia_std import lock as L
from entelia_std.protocol import state_of

from .engine import AdminUser, Engine, NoCredentialApi, ToolError

PREFIX = "pkg-"


class Crash(BaseException):
    """A test's simulated crash of the supervisor at a named point (``crash_at``)."""


@dataclass
class Config:
    engine: str
    engine_admin_token: str
    admin_token: str = ""
    home: Path = Path(".entelia-packages")
    artifacts: Path | None = None
    to: str = "bootstrap:lookup"  # the Admin User's end toward the Configurator
    run_key: str = "bootstrap:run"  # the Admin User's key of the run: its provider ends are <run_key>:admin:<name>
    timeout: float = 60.0


def slug(package: str) -> str:
    return package.replace("/", ".")


def version_prefix(package: str, version: str, digest: str | None) -> str:
    """The name of every credential of this version, but its epoch: ``pkg-<package>@<version>@<digest8>@``."""
    return f"{package_prefix(package)}{version}@{(digest or 'none')[:8]}@"


def package_prefix(package: str) -> str:
    """The name of every credential of this package (``@`` is in no package name)."""
    s = slug(package)
    if len(s) > 32:  # names are at most 64 characters
        import hashlib
        s = hashlib.sha256(package.encode()).hexdigest()[:16]
    return f"{PREFIX}{s}@"


@dataclass
class Supervisor:
    cfg: Config
    on_handoff: Callable[[dict], None] | None = None  # the deployment starts or replaces Workers from a hand-off
    on_withdrawn: Callable[[dict], None] | None = None  # a hand-off withdrawn: its Workers must stop
    crash_at: set[str] = field(default_factory=set)  # tests: points where the supervisor "crashes"
    log: Callable[[str], None] = print

    def __post_init__(self) -> None:
        self.engine = Engine(self.cfg.engine, self.cfg.engine_admin_token, self.cfg.timeout)
        self.admin = AdminUser(self.cfg.engine, self.cfg.admin_token) if self.cfg.admin_token else None
        self.home = Path(self.cfg.home)
        for d in ("tokens", "handoff"):
            (self.home / d).mkdir(parents=True, exist_ok=True)
        os.chmod(self.home / "tokens", 0o700)

    # ---- plumbing ------------------------------------------------------------------------------

    def point(self, name: str) -> None:
        if name in self.crash_at:
            raise Crash(name)

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """One supervisor at a time on this home (the Configurator's generation check covers
        supervisors on different homes)."""
        with open(self.home / "supervisor.lock", "a+") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ToolError(f"another supervisor runs on {self.home}") from None
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def call(self, req: dict, to: str | None = None) -> dict:
        if self.admin is None:
            raise ToolError("give the Admin User's alias token (--admin-token)")
        return self.admin.call(to or self.cfg.to, req, timeout=self.cfg.timeout)

    def configurator(self) -> dict | None:
        """The Configurator's committed state, read from the Engine (works with every Worker
        stopped)."""
        found = [e["state"] for e in self.engine.executors() if e["type"] == "std.configurator"]
        return found[0] if found else None

    def credential_list(self) -> list[dict]:
        return self.engine.credentials()["credentials"]

    # ---- credentials (C1) ----------------------------------------------------------------------

    def handoff_path(self, package: str) -> Path:
        return self.home / "handoff" / f"{slug(package)}.json"

    def token_path(self, name: str) -> Path:
        return self.home / "tokens" / f"{name}.token"

    def issue(self, package: str, version: str, digest: str | None, types: list[str]) -> dict:
        """An enabled credential of this version with its token here, handed off: the existing one,
        or a new one (a credential enabled whose token is not here is disabled first)."""
        prefix = version_prefix(package, version, digest)
        for c in self.credential_list():
            if c["name"].startswith(prefix) and c["state"] == "enabled":
                if self.token_path(c["name"]).exists():
                    return self.handoff(package, version, digest, c["name"])
                self.engine.disable_credential(c["name"])  # its token is lost: never used again
                self.log(f"disabled {c['name']}: its token is not in {self.home / 'tokens'}")
        name = prefix + secrets.token_hex(4)
        token = secrets.token_urlsafe(32)
        path = self.token_path(name)
        tmp = path.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:  # never readable by others
            f.write(token)
        tmp.replace(path)  # the token is kept before the Engine knows it
        self.point("issue:written")
        self.engine.add_credential(name, token, sorted(types))
        self.log(f"issued {name} for {package} {version}")
        self.point("issue:added")
        return self.handoff(package, version, digest, name)

    def handoff(self, package: str, version: str, digest: str | None, name: str) -> dict:
        h = {"package": package, "version": version, "digest": digest, "credential": name,
             "token_file": str(self.token_path(name)), "worker": name}
        path = self.handoff_path(package)
        before = json.loads(path.read_text()) if path.exists() else None
        if before != h:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(h, indent=1))
            tmp.replace(path)
        if before is not None and before["credential"] != name:
            self.token_path(before["credential"]).unlink(missing_ok=True)  # replaced: never handed again
        if self.on_handoff is not None:
            self.on_handoff(h)
        self.point("handoff")
        return h

    def withdraw_handoff(self, package: str) -> None:
        path = self.handoff_path(package)
        if path.exists():
            h = json.loads(path.read_text())
            path.unlink()
            if h["credential"] not in {c["name"] for c in self.credential_list() if c["state"] == "enabled"}:
                self.token_path(h["credential"]).unlink(missing_ok=True)
            if self.on_withdrawn is not None:
                self.on_withdrawn(h)

    def disable(self, names: list[str]) -> list[str]:
        """Disables each (permanently; its rights revoked in the same transaction) and reads the
        Engine's list back: every one of them disabled and holding no right."""
        for n in names:
            self.engine.disable_credential(n)
        listed = {c["name"]: c for c in self.credential_list()}
        bad = [n for n in names if listed.get(n, {}).get("state") != "disabled" or listed[n].get("rights")]
        if bad:
            raise ToolError(f"the Engine does not show these disabled without rights: {bad}")
        handed = {json.loads(f.read_text())["credential"] for f in (self.home / "handoff").glob("*.json")}
        for n in names:
            if n not in handed:     # a hand-off keeps its token until it is replaced or withdrawn: a Worker
                self.token_path(n).unlink(missing_ok=True)  # started from it again is refused and gives up
        return names

    def fence(self, package: str, keep: str | None = None) -> list[str]:
        """Every credential of ``package`` but those of prefix ``keep`` disabled; their names (the
        ones disabled before included). The fence is the credential: a Worker still running under one
        is refused by the Engine from the disable on, whatever it does, and gives up (worker.md §4.4)."""
        mine = [c for c in self.credential_list() if c["name"].startswith(package_prefix(package))
                and (keep is None or not c["name"].startswith(keep))]
        self.disable([c["name"] for c in mine if c["state"] == "enabled"])
        return sorted(c["name"] for c in mine)

    # ---- the switch (C2) -------------------------------------------------------------------------

    def switch(self, package: str, manifest: dict | None = None, digest: str | None = None) -> dict:
        with self.exclusive():
            st = self.configurator()
            if st is None:
                raise ToolError("no Configurator")
            entry = st["lock"].get(package)
            sw = (entry or {}).get("switch")
            if sw is None:
                if manifest is None or digest is None:
                    raise ToolError(f"{package}: no switch in progress; give the new version")
                self.prepared(package, manifest, digest)
                out = self.call({"op": "prepare", "package": package, "manifest": manifest, "digest": digest,
                                 "generation": st["generation"]})
                if "ok" not in out:
                    raise ToolError(f"prepare {package}: {out}")
                sw = out["ok"]["switch"]
                self.log(f"{package}: prepared switch {sw['id']} to {sw['to']['version']}")
                self.point("prepared")
            elif manifest is not None and (sw["to"]["version"], sw["to"]["digest"]) != (
                    str(manifest["metadata"]["version"]), digest):
                raise ToolError(f"{package}: switch {sw['id']} to {sw['to']['version']} is in progress")
            out = self.drive(package, sw["id"])
            out["approved"] = self.approve()
            st = self.configurator()
            assert st is not None  # found above; a Configurator is never removed
            pol = st["policy"]
            if pol["complete"] < pol["version"]:  # a withdrawn package's new version added types
                out["policy"] = self.sync_policy()
            return out

    def prepared(self, package: str, manifest: dict, digest: str) -> None:
        """The new version's artifacts are in the store: its wheel with this digest and its catalog
        entry (when the tool is given the artifacts)."""
        if self.cfg.artifacts is None:
            return
        entry = {"version": str(manifest["metadata"]["version"]), "digest": digest}
        bad = L.restore_problems({package: entry}, Path(self.cfg.artifacts) / "wheels")
        if bad:
            raise ToolError(f"not prepared: {'; '.join(bad)}")

    def drive(self, package: str, sid: int) -> dict:
        """Continues switch ``sid`` from its committed phase to ``active``."""
        while True:
            st = self.configurator()
            entry = (st or {}).get("lock", {}).get(package)
            sw = (entry or {}).get("switch")
            if sw is None or sw["id"] != sid:
                if entry is None or entry.get("version") is None:
                    return {"package": package, "switch": sid, "phase": "abandoned"}
                self.log(f"{package}: switch {sid} active, hosting {entry['version']}")
                return {"package": package, "switch": sid, "phase": "active", "version": entry["version"]}
            to = sw["to"]
            if sw["phase"] == "prepared":
                self.advance(package, sid, "fencing")
                self.point("fencing")
            elif sw["phase"] == "fencing":
                disabled = self.fence(package, keep=version_prefix(package, to["version"], to["digest"]))
                self.log(f"{package}: fenced {disabled}")
                self.point("fenced")
                self.issue(package, to["version"], to["digest"], list(to["types"]))  # only now (C2)
                self.point("issued")
                self.advance(package, sid, "activating", evidence={"disabled": disabled})
                self.point("activating")
            elif sw["phase"] == "activating":
                self.issue(package, to["version"], to["digest"], list(to["types"]))
                self.advance(package, sid, "active")
                self.point("active")
            else:
                raise ToolError(f"{package}: unknown phase {sw['phase']}")

    def advance(self, package: str, sid: int, phase: str, evidence: dict | None = None) -> None:
        out = self.call({"op": "advance", "package": package, "id": sid, "phase": phase,
                         **({"evidence": evidence} if evidence is not None else {})})
        if "ok" not in out:
            raise ToolError(f"advance {package} to {phase}: {out}")

    def abandon(self, package: str) -> dict:
        with self.exclusive():
            sw = ((self.configurator() or {}).get("lock", {}).get(package) or {}).get("switch")
            if sw is None:
                raise ToolError(f"{package}: no switch in progress")
            out = self.call({"op": "abandon", "package": package, "id": sw["id"]})
            if "ok" not in out:
                raise ToolError(f"abandon: {out}")
            return out["ok"]

    # ---- withdrawal (C3) -----------------------------------------------------------------------

    def managed_providers(self) -> dict[str, str]:
        """The Admin User's administrative ends of providers: name → its end's name there."""
        if self.admin is None:
            raise ToolError("give the Admin User's alias token (--admin-token)")
        lead = f"{self.cfg.run_key}:admin:"
        return {k[len(lead):]: k for k in self.admin.ends() if k.startswith(lead) and not k.endswith(":peer")}

    def withdraw(self, package: str, op: str = "withdraw") -> dict:
        with self.exclusive():
            out = self.call({"op": op, "package": package})
            if "ok" not in out:
                raise ToolError(f"{op} {package}: {out}")
            return {**out["ok"], **self.sync_policy()}

    def sync_policy(self) -> dict:
        """Every managed provider brought to the Configurator's policy, in version order, then its
        acknowledgements committed: the withdrawal is complete only once all acknowledged. A provider is
        acknowledged only when it answers ``complete: true`` for the policy's version (provider.md §4.3, D3):
        its whole tree applied it. One that answers ``complete: false`` is reported in ``incomplete`` with
        what it did not apply; the operator ``retry``s or ``detach``es there, and syncs again."""
        st = self.configurator()
        assert st is not None  # its callers run on a system with its Configurator
        pol = st["policy"]
        acked, incomplete = [], {}
        for name, end in sorted(self.managed_providers().items()):
            out = self.call({"op": "policy"}, to=end)
            if "ok" not in out:
                raise ToolError(f"provider {name}: policy: {out}")
            have = out["ok"]["version"]
            # already there: complete when its whole tree has applied the version wholly (``policy``'s ``complete``)
            done: dict = {"complete": out["ok"].get("complete", 0) >= pol["version"]} if have >= pol["version"] else {}
            for version, op, types in pol["log"]:
                if version <= have:
                    continue
                got = self.call({"op": op, "types": types, "version": version}, to=end)
                if "ok" not in got:
                    raise ToolError(f"provider {name}: {op} version {version}: {got}")
                self.point(f"relayed:{name}:{version}")
                done = got["ok"]
            if done.get("complete") is True:
                acked.append(name)
            else:
                incomplete[name] = done.get("not_applied", [])
                self.log(f"provider {name}: version {pol['version']} not applied by all below: {incomplete[name]}")
        out = self.call({"op": "acknowledged", "version": pol["version"], "providers": acked})
        if "ok" not in out:
            raise ToolError(f"acknowledged: {out}")
        return {"policy": pol["version"], "acknowledged": acked, **({"incomplete": incomplete} if incomplete else {})}

    # ---- Root's approved types (registry.md §4.6a, D2) ------------------------------------------

    def approve(self) -> dict | None:
        """Root's approved list brought to the lock: every type the lock hosts, as version ``generation``, through
        Root's admin end (the run's ``ep``, ``run_key`` in the Admin User; admin.md §1.2). A repeat or a later relay
        of an earlier generation changes nothing. ``None`` at generation 0: Root was created with the lock's."""
        st = self.configurator()
        assert st is not None  # its callers run on a system with its Configurator
        if st["generation"] < 1:
            return None
        types = sorted({t for e in st["lock"].values() if isinstance(e, dict) for t in e.get("types") or ()})
        out = self.call({"op": "approve", "types": types, "at": st["generation"]}, to=self.cfg.run_key)
        if "ok" not in out:
            raise ToolError(f"approve: {out}")
        return {"types": types, "at": out["ok"]["at"]}

    # ---- uninstall and unhostable (C4) ---------------------------------------------------------

    def uninstall(self, package: str, dry_run: bool = False) -> dict:
        """Ends hosting (C4). The Configurator is asked first without the ``disabled`` list: it
        refuses for any premise that does not hold, and nothing is fenced for an uninstall that
        cannot be made. Then the package's credentials are disabled and it is asked again. With
        ``dry_run``: the executors that would wait, nothing changed but the providers' policy."""
        with self.exclusive():
            self.engine.credentials()  # E-10 is required: the supervisor must fence it
            st = self.configurator() or {"lock": {}, "uninstalled": {}}
            entry = st["lock"].get(package)
            if entry is None and package in st["uninstalled"]:  # an earlier run ended here: finish it
                disabled = self.fence(package)
                self.withdraw_handoff(package)
                return {"uninstalled": package, "types": sorted(st["uninstalled"][package]["types"]),
                        "disabled": disabled, "approved": self.approve(), "unhostable": self.unhostable()}
            if entry is None:
                raise ToolError(f"{package} is not in the system's lock")
            if not entry.get("withdrawn"):
                raise ToolError(f"{package} is not withdrawn: withdraw it first")
            self.sync_policy()  # every managed provider acknowledged its withdrawal
            self.point("uninstall:synced")
            asked = self.call({"op": "uninstall", "package": package})
            if asked != {"refused": "not_disabled"}:
                raise ToolError(f"uninstall {package}: {asked}")
            if dry_run:
                return {"would_uninstall": package, "unhostable": self.unhostable(without=package)}
            disabled = self.fence(package)
            self.point("uninstall:fenced")
            out = self.call({"op": "uninstall", "package": package, "disabled": disabled})
            if "ok" not in out:  # the lock changed meanwhile: it still hosts the package, so it is served
                conf = self.configurator()
                assert conf is not None  # it has just answered the call
                now = conf["lock"].get(package)
                if now is not None and now.get("version") is not None and not now.get("switch"):
                    self.issue(package, now["version"], now.get("digest"), list(now["types"]))
                raise ToolError(f"uninstall {package}: {out}")
            self.point("uninstall:committed")
            self.withdraw_handoff(package)
            return {**out["ok"], "disabled": disabled, "approved": self.approve(), "unhostable": self.unhostable()}

    def unhostable(self, without: str | None = None) -> list[dict]:
        """Executors of types no locked package hosts (uninstalled, or never installed here), with
        what they are doing: their requests read and not answered, their outstanding calls. They
        wait, with their states committed. ``without``: as if that package were uninstalled."""
        st = self.configurator() or {"lock": {}, "uninstalled": {}}
        if without in st["lock"]:
            st = {**st, "lock": {n: e for n, e in st["lock"].items() if n != without},
                  "uninstalled": {**st["uninstalled"], without: st["lock"][without]}}
        hosted = set()
        for e in st["lock"].values():
            hosted |= set(e.get("types") or {})
            if e.get("switch"):
                hosted |= set(e["switch"]["to"].get("types") or {})
        out = []
        for e in self.engine.executors():
            t = e["type"]
            if t is None or t in hosted:
                continue
            pkg = next(((n, u) for n, u in st.get("uninstalled", {}).items() if t in (u.get("types") or {})), None)
            s = e["state"] if isinstance(e["state"], dict) else {}
            tasks = [{"key": w.get("key"), "op": (w.get("req") or {}).get("op"), "status": w.get("status")}
                     for w in s.get("work") or [] if isinstance(w, dict)]
            tasks += [{"call": c.get("key"), "op": (c.get("req") or {}).get("op")} for c in s.get("calls") or []
                      if isinstance(c, dict)]
            out.append({"executor": e["executor"], "type": t, "package": pkg[0] if pkg else None,
                        "version": pkg[1].get("version") if pkg else None, "executable": e["executable"], "tasks": tasks})
        return out

    # ---- the quiesced boundary (C4, C5) --------------------------------------------------------

    def boundary_problems(self) -> list[str]:
        """Why no quiesced boundary holds now (nothing: it holds): an enabled credential, or the
        unrestricted ``worker_token_file`` token accepted (E-10's list reports it)."""
        listed = self.engine.credentials()
        bad = [f"credential {c['name']} is enabled" for c in listed["credentials"] if c["state"] != "disabled"]
        if listed.get("unrestricted_token"):
            bad.append("the unrestricted worker_token_file token is accepted (server.unrestricted_worker_token): "
                       "Workers holding it can still commit")
        if not bad and not listed.get("quiesced", False):
            bad.append("the Engine does not report the boundary quiesced")
        return bad

    def quiesce(self) -> dict:
        """Every package credential disabled (rights revoked), the hand-offs withdrawn, then the
        boundary checked."""
        names = [c["name"] for c in self.credential_list() if c["name"].startswith(PREFIX) and c["state"] == "enabled"]
        self.disable(names)
        for h in list((self.home / "handoff").glob("*.json")):
            self.withdraw_handoff(json.loads(h.read_text())["package"])
        return {"disabled": names, "problems": self.boundary_problems()}

    def restore_reconcile(self, prefix: int | None = None, expected_generation: int | None = None,
                          lock_file: Path | None = None) -> dict:
        """C5: quiesce, restore (when asked), check, then **new** credentials for the restored lock's
        versions, then any unfinished switch continued from its restored phase."""
        with self.exclusive():
            q = self.quiesce()
            if q["problems"]:
                raise ToolError("not quiesced: " + "; ".join(q["problems"]))
            restored = None
            if prefix is not None:
                if expected_generation is None:
                    raise ToolError("a restore needs --expected-generation")
                restored = self.engine.restore(prefix, expected_generation)
                self.log(f"restored to {prefix}: {restored}")
                self.point("restored")
            return {"quiesced": q["disabled"], "restored": restored, **self.resume(lock_file)}

    def recover(self, lock_file: Path | None = None) -> dict:
        """Disaster recovery (the store replaced by a backup, its credential table with it): the
        E-10 recovery bootstrap disables every credential the backup holds, whatever its state, so
        no token handed out before can act again; the old tokens kept here are deleted. Then as
        after a restore, with new credentials only.

        A credential disabled after the backup is enabled in it, so an Engine serving the replaced
        store accepts old tokens until this runs. The procedure therefore runs ``entelia-server
        credentials disable-all`` on the store before the Engine serves it, then this command (which
        repeats it: nothing is left enabled)."""
        with self.exclusive():
            done = self.engine.disable_all()
            for f in (self.home / "tokens").glob("*.token"):
                f.unlink()
            for h in list((self.home / "handoff").glob("*.json")):
                self.withdraw_handoff(json.loads(h.read_text())["package"])
            problems = self.boundary_problems()
            if problems:
                raise ToolError("not quiesced after the recovery bootstrap: " + "; ".join(problems))
            return {"disabled": done.get("disabled", []), **self.resume(lock_file)}

    def resume(self, lock_file: Path | None) -> dict:
        st = self.configurator()
        lock = st["lock"] if st is not None else json.loads(Path(lock_file).read_text()) if lock_file else None
        if lock is None:
            raise ToolError("no Configurator yet: give the lock to start from (--lock)")
        wanted = {n: e for n, e in lock.items() if e.get("version") is not None}
        bad = self.restore_check(lock)
        if bad:  # nothing is issued: nothing executes
            raise ToolError("not restorable: " + "; ".join(bad))
        issued = []
        for name in sorted(wanted, key=lambda n: n != "entelia/core"):  # the Configurator's package first
            e = wanted[name]
            issued.append(self.issue(name, e["version"], e.get("digest"), list(e.get("types") or {}))["credential"])
        out: dict[str, Any] = {"issued": issued}
        if st is not None:
            out["switches"] = [self.drive(n, e["switch"]["id"]) for n, e in sorted(lock.items()) if e.get("switch")]
            if self.admin is not None:
                out["policy"] = self.sync_policy()
                out["approved"] = self.approve()
        return out

    def restore_check(self, lock: dict) -> list[str]:
        """Every version the lock hosts or switches to is in the artifact store with its digest."""
        if self.cfg.artifacts is None:
            return []
        wheels = Path(self.cfg.artifacts) / "wheels"
        bad = L.restore_problems({n: e for n, e in lock.items() if e.get("version") is not None}, wheels)
        for n, e in sorted(lock.items()):
            if e.get("switch"):
                bad += [f"{x} (switch {e['switch']['id']})" for x in L.restore_problems({n: e["switch"]["to"]}, wheels)]
        return bad

    # ---- purge (C4) ----------------------------------------------------------------------------

    def retained(self, keep: list[Path]) -> tuple[set[tuple[str, str]], set[str]]:
        """``(package, digest)`` pairs whose artifacts are retained, and the types of executors that no
        known entry names (every wheel providing one is retained). Retained for: the current lock;
        every lock a restore can bring back (the one at the horizon, and each change after it); the
        executors that wait now, and at the horizon, for an uninstalled package; the backups
        (``keep``: files of ``references``, or plain locks)."""
        pairs: set[tuple[str, str]] = set()
        loose: set[str] = set()

        def point(st: dict, executors: list[Any]) -> None:
            """What the system at one restorable point needs."""
            pairs.update(references_of(st["lock"]))
            hosted = {t for e in st["lock"].values() for t in (e.get("types") or {})}
            for t in {x for x in executors if x is not None} - hosted:
                u = next(((n, u["digest"]) for n, u in (st.get("uninstalled") or {}).items()
                          if t in (u.get("types") or {}) and u.get("digest")), None)
                if u is not None:
                    pairs.add(u)
                else:
                    loose.add(t)

        empty: dict[str, Any] = {"lock": {}, "uninstalled": {}, "changes": []}
        now = self.configurator() or empty
        point(now, [e["type"] for e in self.engine.executors()])
        then, types = empty, []
        for e in (self.engine.snapshot(self.engine.horizon()).get("executors") or {}).values():
            s = state_of(e["data"])
            if s:
                types.append(s[0])
                if s[0] == "std.configurator":
                    then = s[1]
        point(then, types)
        for ch in (now.get("changes") or [])[len(then.get("changes") or []):]:
            pairs.update((ch["package"], e["digest"]) for e in ch.get("entry") or [] if e.get("digest"))
        for f in keep:
            doc = json.loads(Path(f).read_text())
            if isinstance(doc.get("references"), list):  # what ``references`` wrote beside a backup
                pairs.update((n, d) for n, d in doc["references"])
                loose.update(doc.get("types") or [])
            else:
                pairs.update(references_of(doc))
        return pairs, loose

    def references(self) -> dict:
        """The artifacts this system and its restorable points need, to keep beside a backup of the
        store: a later purge is given it (``--keep``), since a purge cannot see the backups."""
        pairs, types = self.retained([])
        return {"references": sorted(map(list, pairs)), "types": sorted(types)}

    def unstage(self) -> list[str]:
        """The wheels a purge set aside and did not finish with, put back (a killed run)."""
        assert self.cfg.artifacts is not None  # purge, its only caller, has checked it
        staged = Path(self.cfg.artifacts) / ".purging"
        back = sorted(staged.glob("*.whl")) if staged.exists() else []
        for w in back:
            w.replace(Path(self.cfg.artifacts) / "wheels" / w.name)
        return [w.name for w in back]

    def purge(self, keep: list[Path], dry_run: bool = False) -> dict:
        """Deletes the package wheels nothing retains, only inside a verified quiesced boundary:
        checked before, the wheels set aside, checked again (no credential added or enabled, no
        executor of a new type), then deleted; otherwise put back. The answer shows the executors
        that wait for an uninstalled package (theirs are retained)."""
        if self.cfg.artifacts is None:
            raise ToolError("purge needs --artifacts")
        with self.exclusive():
            self.unstage()
            problems = self.boundary_problems()
            if problems and not dry_run:
                raise ToolError("purge only inside a quiesced boundary: " + "; ".join(problems))

            def seen() -> tuple[list[str], set[str]]:
                return sorted(c["name"] for c in self.credential_list()), {e["type"] or "" for e in self.engine.executors()}
            names, types = seen()
            pairs, loose = self.retained(keep)
            gone = []
            for whl in sorted((Path(self.cfg.artifacts) / "wheels").glob("*.whl")):
                ident = wheel_identity(whl)
                if ident is None:
                    continue  # the SDK, entelia-std, third-party: not a Worker Package
                name, digest, provided = ident
                if (name, digest) not in pairs and not provided & loose:
                    gone.append(whl)
            waiting = self.unhostable()
            if dry_run:
                return {"purged": [], "would_purge": [w.name for w in gone], "unhostable": waiting, "problems": problems}
            staged = Path(self.cfg.artifacts) / ".purging"
            staged.mkdir(exist_ok=True)
            for w in gone:
                w.replace(staged / w.name)
            self.point("purge:staged")
            again = self.boundary_problems()
            names2, types2 = seen()
            if names2 != names:
                again.append(f"credentials changed: {sorted(set(names2) ^ set(names))}")
            if types2 - types:
                again.append(f"new executor types {sorted(types2 - types)}")
            if again:
                self.unstage()
                raise ToolError("the boundary did not hold during the purge; nothing deleted: " + "; ".join(again))
            shutil.rmtree(staged)
            return {"purged": [w.name for w in gone], "unhostable": waiting}

    # ---- status --------------------------------------------------------------------------------

    def status(self) -> dict:
        st = self.configurator()
        out: dict[str, Any] = {"configurator": st is not None}
        if st is not None:
            out["generation"] = st.get("generation")
            out["lock"] = {n: {"version": e.get("version"), "digest": (e.get("digest") or "")[:12],
                               "withdrawn": bool(e.get("withdrawn")),
                               **({"switch": {k: e["switch"][k] for k in ("id", "phase")}
                                   | {"to": e["switch"]["to"]["version"]}} if e.get("switch") else {})}
                           for n, e in sorted(st["lock"].items())}
            pol = st.get("policy") or {}
            out["policy"] = {"version": pol.get("version"), "withdrawn": pol.get("withdrawn"),
                             "complete": pol.get("complete")}
            out["uninstalled"] = sorted(st.get("uninstalled") or {})
            out["providers"] = [{"executor": e["executor"], "version": e["state"].get("policy_version"),
                                 "managed": e["state"].get("admin") is not None}
                                for e in self.engine.executors() if e["type"] == "std.provider" and e["state"]]
        try:
            listed = self.engine.credentials()
            out["credentials"] = [{"name": c["name"], "state": c["state"], "rights": len(c.get("rights") or [])}
                                  for c in listed["credentials"]]
            out["unrestricted_token"] = listed.get("unrestricted_token")
            out["quiesced"] = listed.get("quiesced")
        except NoCredentialApi as e:
            out["credentials"] = str(e)
        out["unhostable"] = len(self.unhostable())
        return out


def references_of(lock: dict) -> set[tuple[str, str]]:
    """The ``(package, digest)`` pairs a lock names, a switch's new version included."""
    out = set()
    for n, e in lock.items():
        for x in (e, (e.get("switch") or {}).get("to") or {}):
            if x.get("digest"):
                out.add((n, x["digest"]))
    return out


def wheel_identity(whl: Path) -> tuple[str, str, set[str]] | None:
    """A Worker Package wheel's ``(package name, digest, program types)``; ``None`` for any other."""
    dist = whl.name.split("-")[0]
    module = dist.replace("-", "_")
    with zipfile.ZipFile(whl) as z:
        path = f"{module}/entelia.yaml"
        if path not in z.namelist():
            return None
        manifest = yaml.safe_load(z.read(path))
    return manifest["metadata"]["name"], L.wheel_digest(whl, module), {p["type"] for p in manifest.get("programs") or []}


def wheel_manifest(whl: Path) -> tuple[dict, str]:
    """A wheel's manifest and digest (the switch's new version)."""
    dist = whl.name.split("-")[0]
    module = dist.replace("-", "_")
    with zipfile.ZipFile(whl) as z:
        manifest = yaml.safe_load(z.read(f"{module}/entelia.yaml"))
    return manifest, L.wheel_digest(whl, module)


def wait(pred: Callable[[], Any], timeout: float, what: str) -> Any:
    until = time.monotonic() + timeout
    while True:
        v = pred()
        if v:
            return v
        if time.monotonic() > until:
            raise ToolError(f"timed out: {what}")
        time.sleep(0.2)
