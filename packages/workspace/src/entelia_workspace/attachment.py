"""The issuer's side of an attachment (attachment.md Part I §4; workspace.md Part II §5.1): answered from the
Workspace's committed state alone, with no storage call and nothing kept about the holder.

**Kinds.** A driver offers the kind its backend declares (``filesystem/v1``, ``s3/v1``; a Worker's own driver
``<driver>/v1``) and the connections it can serve. The answer states the scope, the excluded paths, whether versions
can return, which conditional changes the storage supports for holders, and whether a change can carry a request tag.

**Credential references** (attachment.md §4.2, decision D4). Where the Worker's configuration names a minting key for
the resource (``attach_credentials: {<resource>: {key_env, lifetime_s?, issuer?}}``), the answer carries an opaque
reference: the resource, scope, mode and expiry this issuer states, sealed with that key (an HMAC; the key is never in
a request, a commit or an answer). The reference names **no holder**: a credential service (``redeem``) checks its
seal, resource, scope, mode and expiry, and that the redeeming Worker is in the deployment's trusted Worker set, every
time; within those checks it is a bearer reference, and never holder-only isolation. The real short-lived credential
is the credential service's, and never reaches the Engine."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any

from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std import scope as S

from . import targets
from .requests import refuse

OWN = ["/.entelia-resource", "/.entelia"]       # the issuer's own paths, never a holder's
NEVER = ["**/.entelia"]                         # what no attachment gives, whatever the creator lists


def excluded(listed: list[str]) -> list[str]:
    """The issuer's own paths, ``NEVER``, then what the creator listed, each once."""
    return list(dict.fromkeys([*OWN, *NEVER, *listed]))
LIFETIME_S = 900                                # of a reference, unless the Worker's configuration says otherwise


def offered(driver: str) -> tuple[str, tuple[str, ...], Any]:
    """The kind, the connections and the declared facts of a driver's backend."""
    facts = targets.facts(driver)
    if facts is None:
        return f"{driver}/v1", ("copy",), None
    return facts.kind, tuple(facts.connections), facts


def issue(s: Any, prefix: str, mode: str, req: dict) -> dict:
    """``attach`` through an end of scope ``(prefix, mode)``: an attachment for exactly the asked scope, or one refusal
    of attachment.md §5."""
    asked = S.norm(req.get("prefix", prefix))
    assert asked is not None                    # the handler has checked its form
    if not S.within(asked, prefix) or (req["mode"] == "rw" and mode != "rw"):
        return P.refused("beyond_scope")
    kind, connections, facts = offered(s.driver)
    if kind not in req["kinds"]:
        return refuse("no_common_kind", offered=[kind])
    if req["connection"] not in connections:
        return refuse("connection_unsupported", offered=list(connections))
    copy = req["connection"] == "copy"
    can = facts is not None and copy
    credential = minted(s.resource, asked, req["mode"])
    return P.ok({"attachment": {
        "kind": kind, "connection": req["connection"], "resource": s.resource, "scope": {"prefix": asked, "mode": req["mode"]},
        "excluded": excluded(s.attach_excluded), "versions_return": True if facts is None else bool(facts.versions_return),
        "conditional": {"replace": can and hasattr(facts, "replace_if"), "delete": can and bool(facts.conditional_delete)},
        "proof": can and bool(facts.proof), "credential": credential, "enforced": "storage" if credential else "holder"}})


# ---- credential references ----------------------------------------------------------------------------------------


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(t: str) -> bytes:
    return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))


def seal(claims: dict, key: bytes) -> str:
    body = _b64(json.dumps(claims, sort_keys=True, separators=(",", ":")).encode())
    return f"v1.{body}.{_b64(hmac.new(key, body.encode(), hashlib.sha256).digest())}"


def mintable(resource: str) -> None:
    """Raises ``NotHere`` where the Worker's configuration names a minting key for the resource that this Worker does
    not have: asked before ``ISSUE`` records anything, so that such a Worker commits nothing (workspace.md II §5)."""
    said = (runtime.config().get("attach_credentials") or {}).get(resource)
    if said and not os.environ.get(said["key_env"], ""):
        raise runtime.NotHere(f"the minting key for {resource!r} is not in {said['key_env']}")


def minted(resource: str, prefix: str, mode: str) -> dict | None:
    """A reference for the scope, where this Worker has a minting key for the resource; else None."""
    said = (runtime.config().get("attach_credentials") or {}).get(resource)
    if not said:
        return None
    key = os.environ.get(said["key_env"], "")
    if not key:
        raise runtime.NotHere(f"the minting key for {resource!r} is not in {said['key_env']}")
    expires = int(time.time()) + int(said.get("lifetime_s") or LIFETIME_S)
    issuer = said.get("issuer") or runtime.executor() or "workspace"
    claims = {"iss": issuer, "resource": resource, "prefix": prefix, "mode": mode, "exp": expires}
    return {"ref": seal(claims, key.encode()), "expires": expires}


class Refused(Exception):
    """A reference that gets nothing, and why."""


def redeem(ref: str, keys: dict[str, bytes], trusted: set[str], worker: str, now: float | None = None) -> dict:
    """The credential service's check (attachment.md §9), every time: a reference sealed by an issuer whose key the
    deployment accepts, not expired, redeemed by a Worker of its trusted set. The claims it grants (resource, prefix,
    mode, exp): what the storage then limits the real credential to. No holder is checked: none is named."""
    try:
        version, body, mac = ref.split(".")
        claims = json.loads(_unb64(body))
    except ValueError:
        raise Refused("not_a_reference") from None
    key = keys.get(claims.get("iss")) if version == "v1" and isinstance(claims, dict) else None
    if key is None or not hmac.compare_digest(_unb64(mac), hmac.new(key, body.encode(), hashlib.sha256).digest()):
        raise Refused("bad_seal")
    if (time.time() if now is None else now) >= claims["exp"]:
        raise Refused("expired")
    if worker not in trusted:
        raise Refused("untrusted_worker")
    return {k: claims[k] for k in ("resource", "prefix", "mode", "exp")}
