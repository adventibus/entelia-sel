"""Auth's credential store (auth.md §II.6): every outside operation kept under its ``call_id``.

It stands over the store the Worker binds for the trust domain (``entelia_std.credentials``: files or OpenBao) and
writes grants in the form the using services resolve (``Vault.resolve``: issuer, resource, principal, expiry). What
it adds is kept beside them, in the store's own kept entries, never in Auth's state:

- ``auth-calls``: per ``call_id``, what the operation did (``issuing`` → ``done``; ``started`` for an OAuth refresh
  whose outside step began; ``fenced``/``ended`` once ``lookup`` closed it). This is ``reconcile``'s evidence, and the
  fence that keeps a repeat of a ``call_id`` from doing more than its first execution;
- ``auth-principals``: per issuer and principal, the grants issued (reference, generation, resource, scope, expiry,
  revoked), for a revoke by principal, for telling ``revoked`` from unknown, and for the sweep;
- ``auth-meta``: the last generation given. A generation only grows: ``max(now in ns, last + 1)``.

**Limits it states.** It keeps each index by read-modify-write: one Auth executor per issuer is safe (its activations
never overlap); several executors of one issuer writing at once could lose an index entry. It cannot revoke a token at
the authorization server (``revokes_outside`` is false), and it cannot give a secret limited to more than one scope per
resource: the using services resolve a reference by its resource alone (``Vault.resolve``), so each resource has
exactly one scope here (``credential_scopes``, or an OAuth resource's configured ``scope``), and ``use`` by default.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
import urllib.parse
from typing import Any

from entelia_std import credentials, oauth, runtime

CALLS, PRINCIPALS, META = "auth-calls", "auth-principals", "auth-meta"
DEFAULT_SCOPE = "use"
REFERENCE = re.compile(r"^cred-[0-9a-f]{24}$")


class ScopeUnsupported(Exception):
    """The resource cannot be given a secret limited to this scope."""


class ScopeMismatch(Exception):
    """The authorization obtained is not for exactly the scope asked."""


class OutsideUnsupported(Exception):
    """``outside: true`` cannot be served by this store."""


class Fenced(Exception):
    """The ``call_id`` was closed by ``lookup``: nothing more is done under it."""


class Unknown(Exception):
    """Something was written or sent, and how it ended is not known."""


def _name(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:40]


def now_ms() -> int:
    return int(time.time() * 1000)


class AuthStore:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.vault = credentials.store(cfg)
        if not isinstance(self.vault, credentials.Vault):
            raise runtime.NotHere("the credential store keeps no entries of its own (not a credentials.Vault)")
        self.issuer = credentials.issuer(cfg)

    # ---- what it states about itself ------------------------------------------------------------------------------

    def capabilities(self) -> dict[str, bool]:
        """``dedup_all``: every outside operation is kept under its ``call_id`` (true unless the operator says
        otherwise, ``credential_store: {dedup_all: false}``); ``revokes_outside``: never here;
        ``refresh_reuse_tolerated``: what the operator states of the authorization servers."""
        said = self.cfg.get("credential_store") or {}
        return {"dedup_all": said.get("dedup_all", True) is True, "revokes_outside": False,
                "refresh_reuse_tolerated": said.get("refresh_reuse_tolerated", False) is True}

    def scopes(self, resource: str) -> tuple[list[str], str]:
        """The scopes the store can enforce for ``resource``, and its default: one, as the module says."""
        conf = oauth.configured(self.cfg, resource)
        scope = (conf.get("scope") or DEFAULT_SCOPE) if conf is not None \
            else (self.cfg.get("credential_scopes") or {}).get(resource, DEFAULT_SCOPE)
        return [scope], scope

    def resources(self) -> list[str]:
        """The resources whose scopes the configuration names: ``credential_scopes`` and the OAuth ones."""
        return sorted({*(self.cfg.get("credential_scopes") or {}), *(self.cfg.get("oauth") or {})})

    # ---- the kept entries ------------------------------------------------------------------------------------------

    def _get(self, kind: str, name: str) -> dict | None:
        try:
            return self.vault.kept_get(kind, name)
        except OSError as e:
            raise credentials.StoreUnavailable(f"{kind}: {type(e).__name__}") from None

    def _put(self, kind: str, name: str, value: dict) -> None:
        try:
            self.vault.kept_put(kind, name, value)
        except OSError as e:
            raise credentials.StoreUnavailable(f"{kind}: {type(e).__name__}") from None

    def _call(self, call_id: str) -> dict | None:
        return self._get(CALLS, _name(call_id))

    def _keep_call(self, call_id: str, rec: dict) -> None:
        self._put(CALLS, _name(call_id), rec)

    def _index(self, principal: str) -> list[dict]:
        return (self._get(PRINCIPALS, _name(self.issuer, principal)) or {}).get("grants", [])

    def _keep_index(self, principal: str, grants: list[dict]) -> None:
        self._put(PRINCIPALS, _name(self.issuer, principal), {"grants": grants})

    def _generation(self) -> int:
        last = (self._get(META, "generation") or {}).get("last", 0)
        gen = max(time.time_ns(), last + 1)
        self._put(META, "generation", {"last": gen})
        return gen

    def _grant(self, iota: str, resource: str) -> dict | None:
        """The grant ``iota`` stands for at ``resource`` in this issuer (``credentials.Vault.grant``), or ``None``."""
        try:
            return self.vault.grant(iota, resource)
        except OSError as e:
            raise credentials.StoreUnavailable(f"grant: {type(e).__name__}") from None

    def _delete_grant(self, iota: str) -> None:
        try:
            self.vault.revoke(iota)
        except OSError as e:
            raise credentials.StoreUnavailable(f"grant: {type(e).__name__}") from None

    def _end_grant(self, principal: str, iota: str) -> None:
        """``iota`` resolves no more, and its index entry says so until it would have expired."""
        self._delete_grant(iota)
        grants = self._index(principal)
        for g in grants:
            if g["cred"] == iota:
                g["revoked"] = True
        self._keep_index(principal, grants)

    # ---- grants ----------------------------------------------------------------------------------------------------

    def held(self, iota: str, principal: str) -> dict | None:
        """The grant ``iota`` of ``principal`` in this issuer, ``{resource, scope, revoked}``; None if it is not one
        (another principal's, another issuer's, swept, or never issued)."""
        if not isinstance(iota, str) or not REFERENCE.match(iota):
            return None
        entry = next((g for g in self._index(principal) if g["cred"] == iota), None)
        if entry is None:
            return None
        revoked = entry.get("revoked", False) or self._grant(iota, entry["resource"]) is None
        return {"resource": entry["resource"], "scope": entry["scope"], "revoked": revoked}

    def issue(self, call_id: str, resource: str, principal: str, scope: str, ttl_s: int, consent: bool = True) -> dict:
        """A reference for exactly ``(principal, resource, scope)``, kept under ``call_id``: a repeat returns the same.
        ``KeyError``: no secret or OAuth client for the resource; ``ScopeUnsupported``; ``ScopeMismatch``: the token
        held was granted for another scope; ``oauth.AuthorizationRequired``: consent first (``consent``: else
        ``KeyError("no_token")`` without starting a flow); ``StoreUnavailable``: nothing handed out."""
        rec = self._call(call_id)
        if rec is not None:
            return self._go_on(call_id, rec, "issue")
        if scope not in self.scopes(resource)[0]:
            if oauth.configured(self.cfg, resource) is None and self.vault.secret(resource) is None:
                raise KeyError(resource)
            raise ScopeUnsupported(scope)
        self._authorized(resource, principal, scope, consent)
        return self._write_grant(call_id, {"op": "issue", "principal": principal, "resource": resource, "scope": scope}, ttl_s)

    def _authorized(self, resource: str, principal: str, scope: str, consent: bool) -> None:
        conf = oauth.configured(self.cfg, resource)
        if conf is None:
            if self.vault.secret(resource) is None:
                raise KeyError(resource)
            return
        if oauth.token(self.cfg, resource, principal) is None:
            if not consent:
                raise KeyError("no_token")
            raise oauth.AuthorizationRequired(oauth.begin(self.cfg, resource, principal))
        granted = (self._get("oauth-tokens", oauth._name(principal, resource)) or {}).get("scope")
        if granted is not None and granted != scope:   # the store kept what was granted: exactly that, or nothing
            raise ScopeMismatch(granted)

    def _write_grant(self, call_id: str, what: dict, ttl_s: int) -> dict:
        """``issuing`` is kept first, with the reference: a repeat or a ``lookup`` then knows which grant is the call's."""
        expires = now_ms() + ttl_s * 1000
        rec = {**what, "state": "issuing", "cred": "cred-" + secrets.token_hex(12), "gen": self._generation(), "expires_at": expires}
        self._keep_call(call_id, rec)
        return self._go_on(call_id, rec, what["op"])

    def _go_on(self, call_id: str, rec: dict, op: str) -> dict:
        """A ``call_id`` kept before: its result, or the rest of its first execution; never more."""
        if rec["state"] in ("fenced", "ended") or rec.get("op") != op:
            raise Fenced(call_id)
        if rec["state"] == "started":
            raise Unknown("an outside refresh began and its result was not written")
        if rec["state"] == "issuing":
            try:
                if self._grant(rec["cred"], rec["resource"]) is None:
                    self.vault._create(rec["cred"], {"issuer": self.issuer, "resource": rec["resource"], "principal": rec["principal"],
                                                     "scope": rec["scope"], "issued_at": time.time(), "expires_at": rec["expires_at"] / 1000,
                                                     "call_id": call_id, "generation": rec["gen"]})
                grants = [g for g in self._index(rec["principal"]) if g["cred"] != rec["cred"]]
                self._keep_index(rec["principal"], [*grants, {"cred": rec["cred"], "gen": rec["gen"], "resource": rec["resource"],
                                                              "scope": rec["scope"], "expires_at": rec["expires_at"]}])
                self._keep_call(call_id, {**rec, "state": "done"})
            except (OSError, credentials.StoreUnavailable) as e:   # a grant perhaps written that nobody holds: harmless
                raise credentials.StoreUnavailable(f"grant: {type(e).__name__}") from None
            try:
                self.sweep(rec["principal"])
            except credentials.StoreUnavailable:    # the next issue sweeps
                pass
        return {"cred": rec["cred"], "resource": rec["resource"], "scope": rec["scope"], "expires_at": rec["expires_at"]}

    def refresh(self, call_id: str, iota: str, principal: str, ttl_s: int) -> dict:
        """A new reference for the same ``(principal, resource, scope)`` as ``iota``. For an OAuth resource the
        principal's token is refreshed first if it has expired; that outside step is kept as ``started`` before it,
        so a repeat after it, with no written result, raises ``Unknown`` and sends nothing."""
        rec = self._call(call_id)
        if rec is not None:
            return self._go_on(call_id, rec, "refresh")
        was = self.held(iota, principal)
        if was is None:
            raise KeyError("unknown_credential")
        what = {"op": "refresh", "principal": principal, "resource": was["resource"], "scope": was["scope"]}
        if oauth.configured(self.cfg, was["resource"]) is not None:
            self._keep_call(call_id, {**what, "state": "started"})
            try:
                tok = oauth.token(self.cfg, was["resource"], principal)
            except credentials.StoreUnavailable:    # oauth.py: refused before anything was sent
                self.vault.kept_delete(CALLS, _name(call_id))
                raise
            except Exception as e:                  # noqa: BLE001 — sent, and no usable answer
                raise Unknown(f"the token refresh: {type(e).__name__}") from None
            if tok is None:                         # the authorization server wants consent again
                self.vault.kept_delete(CALLS, _name(call_id))
                raise oauth.AuthorizationRequired(oauth.begin(self.cfg, was["resource"], principal))
        return self._write_grant(call_id, what, ttl_s)

    # ---- revocation ------------------------------------------------------------------------------------------------

    def revoke(self, call_id: str, iota: str, principal: str, outside: bool) -> dict:
        """``iota``, a reference of ``principal``: it resolves to nothing. ``KeyError`` if it is not one."""
        if outside and not self.capabilities()["revokes_outside"]:
            raise OutsideUnsupported()
        rec = self._call(call_id)
        if rec is None:
            if self.held(iota, principal) is None:
                raise KeyError("unknown_credential")
            rec = {"op": "revoke", "state": "started", "principal": principal, "creds": [iota]}
            self._keep_call(call_id, rec)
        return self._revoked(call_id, rec, "revoke")

    def revoke_principal(self, call_id: str, principal: str, resource: str | None, outside: bool) -> dict:
        """Every reference of ``principal`` (for ``resource``) issued up to the generation given last when the call
        first ran (``upto``), and never one issued after it: a repeat ends only the references recorded then."""
        if outside and not self.capabilities()["revokes_outside"]:
            raise OutsideUnsupported()
        rec = self._call(call_id)
        if rec is None:
            upto = (self._get(META, "generation") or {}).get("last", 0)
            creds = [g["cred"] for g in self._index(principal) if g["gen"] <= upto and resource in (None, g["resource"])]
            rec = {"op": "revoke_principal", "state": "started", "principal": principal, "upto": upto, "creds": creds}
            self._keep_call(call_id, rec)
        return self._revoked(call_id, rec, "revoke_principal")

    def _revoked(self, call_id: str, rec: dict, op: str) -> dict:
        if rec.get("op") != op or rec["state"] == "fenced":
            raise Fenced(call_id)
        if rec["state"] == "started":
            try:
                for iota in rec["creds"]:
                    self._end_grant(rec["principal"], iota)
                rec = {**rec, "state": "done"}
                self._keep_call(call_id, rec)
            except (OSError, credentials.StoreUnavailable) as e:     # some may be ended already
                raise Unknown(f"revoke: {type(e).__name__}") from None
        return {"revoked": len(rec["creds"]), "outside": 0}

    # ---- evidence --------------------------------------------------------------------------------------------------

    def lookup(self, call_id: str) -> str:
        """``done``, ``none`` or ``unknown`` for the call kept under ``call_id``. ``none`` fences it in the same write;
        ``done`` of an issue or refresh ends the grant written under it (nobody holds it); a revoke begun is finished
        (only the references it recorded). Asked again, the same, and nothing more changes."""
        rec = self._call(call_id)
        if rec is None:
            self._keep_call(call_id, {"state": "fenced"})
            return "none"
        st, op = rec["state"], rec.get("op")
        if st == "fenced":
            return "none"
        if op in ("revoke", "revoke_principal"):
            self._revoked(call_id, rec, op)
            return "done"
        if st == "started":
            return "unknown"
        if st == "ended":
            return rec["found"]
        found = "done" if st == "done" or self._grant(rec["cred"], rec["resource"]) is not None else "none"
        self._end_grant(rec["principal"], rec["cred"])
        self._keep_call(call_id, {**rec, "state": "ended", "found": found})
        return found

    def sweep(self, principal: str) -> None:
        """The principal's expired grants leave: the grant and its index entry (a revoked one with them)."""
        now, grants = now_ms(), self._index(principal)
        live = [g for g in grants if g["expires_at"] > now]
        if len(live) != len(grants):
            for g in grants:
                if g["expires_at"] <= now:
                    self._delete_grant(g["cred"])
            self._keep_index(principal, live)

    # ---- consent ---------------------------------------------------------------------------------------------------

    @staticmethod
    def flow_of(url: str) -> str:
        """The name the store keeps a pending authorization under, from its URL (its ``state``)."""
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("state", [""])[0]
        return _name(state)

    def flow(self, name: str) -> str:
        """``waiting`` (the consent is not completed), ``expired`` (asked too long ago) or ``gone`` (completed, or
        dropped: the token, if any, tells)."""
        pending = self._get("oauth-pending", name)
        if pending is None:
            return "gone"
        return "expired" if time.time() - pending.get("at", 0) > oauth.PENDING_S else "waiting"
