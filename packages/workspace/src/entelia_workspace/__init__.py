"""Workspace (SEL11): scoped file storage; new scoped ends only by the service. The state names the
storage ``driver`` and ``resource`` (``targets``): the executor selects its backend, the Worker
connects to it."""

from __future__ import annotations

import base64
from typing import Any

from entelia import ABSENT, transition
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std import scope as S
from entelia_std.tool import ToolService, ToolState, first

from entelia_std import runtime

from . import parts, targets
from .backend import OutOfScope, StorageBackend, Unavailable


class WorkspaceState(ToolState):
    format: int = 3
    resource: str = ""  # the storage's identity, the same for every Worker serving it (targets)
    driver: str = "filesystem"  # which backend: "filesystem", "s3", or a Worker's own (targets)
    scopes: list[list] = []  # [end, prefix, mode]


class Workspace(ToolService):
    """Scoped file storage (SEL11). Every end the service reads through has a recorded scope
    ``[end, prefix, mode]`` or none (fail-closed: nothing is done for it). New scoped ends are made
    only by the service itself (``narrow``, ``derive``)."""

    type = "std.workspace"
    State = WorkspaceState
    EFFECT = "idempotent"  # the Tool's one class (SEL4): writes, deletes and parts are idempotent, and so is a read
    OPS = {"read": "invoke", "list": "invoke", "stat": "invoke", "attach": "invoke", "write": "invoke",
           "delete": "invoke", **{op: "invoke" for op in parts.OPS}, "narrow": "local", "derive": "local"}
    READS = ("read", "list", "stat", "write_status")  # they change nothing outside: not in the ledger
    PARAMS: dict = {}  # the resource and scopes are the provider's, never a caller's
    KEPT = ("scopes",)  # a scope stays while its end comes back and the channel closes
    BINDINGS = ("scopes",)  # then it is forgotten: nothing can arrive through a closed end

    # Its effects (external-effects.md): every operation may be repeated, so none is ever uncertain and
    # nothing is declared about when one can no longer complete. Contents stay out of the ledger.
    retain_results = False

    def target(self, s: WorkspaceState, job: dict) -> dict:
        scope = self.scope(s, job["via"])
        return {"driver": s.driver, "resource": s.resource, "prefix": scope[1] if scope else None}

    def shown(self, req: dict) -> dict:
        return {k: v for k, v in req.items() if k not in ("text", "data")}

    def answer_bytes(self, req: dict) -> int:
        """A file's content or a directory's names; the others answer in a few words."""
        return bounds.content() if req.get("op") in ("read", "list") else bounds.SMALL

    @staticmethod
    def scope(s: WorkspaceState, via: P.Ref) -> list | None:
        return next((k for k in s.scopes if k[0] == via), None)

    @transition(moves={"work": [("accepted", ABSENT)], "record": [(ABSENT, "done")]},
                when=lambda g: first(g, "accepted") is not None)
    def scope_end(self, tx: Any) -> None:
        """``narrow`` or ``derive``: a new end of a scope within the reading end's, made by the
        service and recorded with it; refused (and not recorded) beyond it."""
        job = first(tx, "accepted")
        tx.state.work.remove(job)
        job = {k: job[k] for k in ("via", "key", "req")}
        req = job["req"]
        s = self.scope(tx.state, job["via"])
        if s is None:
            return self.answer(tx, job, P.refused("no_scope"))
        prefix, mode = s[1], s[2]
        if req["op"] == "narrow":
            prefix = S.norm(req.get("prefix"))
            mode = req.get("mode", s[2])
            if prefix is None or not S.within(prefix, s[1]) or mode not in ("r", "rw") \
                    or (mode == "rw" and s[2] != "rw"):
                return self.answer(tx, job, P.refused("beyond_scope"))
        if tx.owns(P.ep(job["via"])):
            self.issue_end(tx, job, tx.state.scopes, [prefix, mode])

    def invoke(self, s: WorkspaceState, job: dict) -> dict:
        req = job["req"]
        scope = self.scope(s, job["via"])
        if scope is None:
            return P.refused("no_scope")
        _, prefix, mode = scope
        if req["op"] == "attach":  # a credential within the scope (H_K, SEL12)
            return P.ok({"driver": s.driver, "resource": s.resource, "prefix": prefix, "mode": mode})
        path = S.norm(req.get("path"))
        # the scope named (the caller's own): a model that sent "users/a", "" or "/" can correct it
        outside = P.refused(f"out_of_scope: path must be absolute, within {prefix}")
        if path is None or not S.within(path, prefix) or targets.hidden(path):
            return outside
        store: StorageBackend = targets.resolve(s.driver, s.resource, runtime.config())  # Unresolvable: no answer
        try:
            return self.operate(store, s.resource, prefix, mode, path, req)
        except OutOfScope:
            return outside
        except Unavailable:
            return P.refused("unavailable")

    @staticmethod
    def operate(store: StorageBackend, resource: str, prefix: str, mode: str, path: str, req: dict) -> dict:
        op = req["op"]
        if op == "read":
            return read(store, resource, prefix, path, req)
        if op == "list":
            names = store.list(resource, prefix, path)
            out = P.ok({"names": [n for n in names if not targets.hidden(f"{path.rstrip('/')}/{n}")]})
            if bounds.size(out) > bounds.content():
                return P.refused(f"too_large: {len(names)} names in one directory")
            return out
        if op == "stat":
            st = store.stat(resource, prefix, path)
            return P.ok(st) if st is not None else P.refused("not_found")
        if mode != "rw":
            return P.refused("read_only")
        if op in parts.OPS:
            return parts.operate(store, resource, prefix, path, req, runtime.config())
        if op == "delete":
            return P.ok({"deleted": store.delete(resource, prefix, path)})
        text = req.get("text") if req.get("encoding") != "base64" else _decoded(req.get("data"))
        if not isinstance(text, (str, bytes)):
            return P.refused("bad_request")
        if req.get("exclusive") is True:  # immutable: created once, never replaced (a retry is ok)
            return P.ok() if store.create(resource, prefix, path, text) else P.refused("exists")
        store.write(resource, prefix, path, text)
        return P.ok()


def read(store: StorageBackend, resource: str, prefix: str, path: str, req: dict) -> dict:
    """A file's text, or its bytes (``encoding: base64``): whole, or the part ``offset``, ``length``
    (bytes) name, with the file's ``size`` and where the ``next`` part starts (text is cut between
    characters); with the file's ``version``: another one, and the file has changed since. An answer is
    committed by its reader too, so more than ``bounds.content`` is refused, with the size, before
    anything is read."""
    binary, part = req.get("encoding") == "base64", "offset" in req or "length" in req
    most = (bounds.content() - bounds.SMALL) // 4 * 3 if binary else bounds.content() - bounds.SMALL
    offset, length = req.get("offset", 0), req.get("length", most)
    if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in (offset, length)):
        return P.refused("bad_request")
    st = store.stat(resource, prefix, path)
    if st is None or st.get("kind") != "file":
        return P.refused("not_found")
    size, version = st["size"], st.get("version")
    if min(length, size) > most or not part and size > most:
        return P.refused(f"too_large: {size} bytes, at most {most} in one read: read it in parts with offset and length")
    if hasattr(store, "read_version"):  # the bytes, the size and the version are of one file
        found = store.read_version(resource, prefix, path, offset, length if part else most + 1)
        data, size, version = found or (None, size, version)
    elif not part:
        data = store.read_bytes(resource, prefix, path)
    elif offset >= size or not length:
        data = b""
    elif hasattr(store, "read_range"):
        data = store.read_range(resource, prefix, path, offset, length)
    else:  # a Worker's own driver without it
        data = (store.read_bytes(resource, prefix, path) or b"")[offset:offset + length]
    if data is None:
        return P.refused("not_found")
    if len(data) > most:  # it grew since
        return P.refused(f"too_large: {len(data)} bytes, at most {most} in one read: read it in parts with offset and length")
    said = {"version": version} if version else {}
    if binary:
        return P.ok({"data": base64.b64encode(data).decode(), **({"size": size, "next": offset + len(data)} if part else {}), **said})
    try:
        text = data.decode()
    except UnicodeDecodeError as e:
        if not part or offset + len(data) >= size or e.start < len(data) - 3:
            return P.refused("not_found")  # not text
        data = data[:e.start]  # the part ends inside a character: the next one starts with it
        text = data.decode()
    return P.ok({"text": text, **({"size": size, "next": offset + len(data)} if part else {}), **said})


def _decoded(data: object) -> bytes | None:
    """A base64 ``data`` field's bytes; None if it is not valid base64."""
    if not isinstance(data, str):
        return None
    try:
        return base64.b64decode(data, validate=True)
    except ValueError:
        return None
