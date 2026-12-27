"""SEL11: the Workspace contract W0–W3 (``Workspace.Contract``; T0–T3 are ``tools``'s), from the
Lean statements (``SEL/Workspace.lean``), on every ``std.workspace`` executor.

**The instance read as Formal's.** A scope is ``(prefix, mode)``; ``σ' ⊑ σ`` when ``prefix'`` lies
in ``prefix`` by whole path segments and ``mode'`` gives nothing ``mode`` does not. ``within(o, σ)``:
the path of ``o`` lies in ``prefix``, and ``o`` changes files only if the mode is ``rw``. The
requests: ``narrow(σ')``; ``derive``, which is ``narrow`` to the reading end's own scope; ``attach``,
for that same scope; every other operation is an ``op(o)``. A narrowing's result names ``ē``, the
requester's new end; its dual is the service's, which the scope record must name.

Rules: ``W0/changed``, ``W0/removed``, ``W0/new``, ``W0/initial``, ``W0/decode``; ``W1``; ``W2``; ``W3``;
``parts/kept``, ``parts/whole``: a file written in parts (programs.md §10.1) is the one announced. A part said to be kept lies
within the file's ``size``, and what is said to come next is not before its end; and an upload said to
be ended had, in the order of their offsets, parts that together are ``size`` bytes with that ``sha256``.
The storage can have a part whose answer is in no history (its session ended first, or a restore took it
back). Who continues such an upload learns where it stands from the storage, so that answer (``next``,
or a refusal's typed ``next``) counts as evidence of the parts before it, and their digest is then not compared.

A refusal is no result and needs no scope, except that a refusal that tells about the storage (a
file's absence, say) for an operation outside the scope is reported under ``W2/told``: fail-closed
means nothing is learned either."""

from __future__ import annotations

import base64
import hashlib
import posixpath
from typing import Any

from .commits import Commit, Contract, dual, end, ok, outcome
from .tools import introduced, record

CHANGES = ("write", "delete", "mkdir", "move", "edit", "write_part", "write_end", "write_cancel")
LOCAL = ("narrow", "derive", "attach", "describe", "holders", "close", "check_effect", "record_resolution", "resolver",
         "reconcile", "unsettled")     # no file operation: W2 asks nothing of them
MANAGEMENT = ("uploads", "cancel_upload")   # through the management end: staged parts only, no caller's path
UPLOAD = ("write_part", "write_end", "write_status", "write_cancel")
NEXT = ("wrong_order", "missing_part")     # refusals that say where the next part starts (workspace.md §5: typed ``next``)
SCOPE_REFUSALS = ("no_scope", "out_of_scope", "beyond_scope", "bad_request", "program_error", "not_permitted", "ending",
                  "unsupported")  # tell nothing of the storage


def next_part(out: Any) -> int | None:
    """Where a parts refusal says the next part starts: ``{why: wrong_order | missing_part, next}``; else None."""
    r = out.get("refused") if isinstance(out, dict) else None
    n = r.get("next") if isinstance(r, dict) and r.get("why") in NEXT else None
    return n if isinstance(n, int) and not isinstance(n, bool) else None


def segments(path: Any) -> list[str] | None:
    """An absolute path's segments, or ``None``; ``..`` is resolved as the storage would."""
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
        return None
    return [p for p in posixpath.normpath(path).split("/") if p]


def inside(path: Any, prefix: Any) -> bool:
    p, q = segments(path), segments(prefix)
    return p is not None and q is not None and p[:len(q)] == q


def below(a: tuple, b: tuple) -> bool:
    """``a ⊑ b``."""
    return inside(a[0], b[0]) and (a[1] == b[1] or (a[1], b[1]) == ("r", "rw"))


def scopes(x: dict) -> dict[str | None, tuple]:
    return {end(e): (prefix, mode) for e, prefix, mode in x.get("scopes") or []}


class WorkspaceContract(Contract):
    name = "workspace"

    def __init__(self) -> None:
        super().__init__()
        self.uploads: dict[tuple, tuple[Any, int]] = {}  # (storage, prefix, path, upload, size, sha256) → (hash so far, or None, next)

    def step(self, c: Commit) -> None:
        for e, child in c.spawns:
            t, x = c.after.states.get(child, (None, {}))
            for s in scopes(x) if t == "std.workspace" else ():  # InitialScopes
                self.met["initial scope"] += 1
                assert s is not None  # an end the state holds; indexing fails on None
                ch = c.after.channels.get(s[:-1])
                if ch is None or ch[s[-1]]["owner"] != child:
                    self.fail("W0/initial", c, f"{child} created with a scope for {s}, not an end of its own")
        if c.type != "std.workspace":
            return
        for x in (c.view, c.final):
            if x is not None and len(scopes(x)) != len(x.get("scopes") or []):
                self.fail("W0/decode", c, "two scopes for one end")
        if c.final is None:
            return
        self.kept(c)
        self.results(c)

    def kept(self, c: Commit) -> None:
        """W0."""
        assert c.final is not None  # ``step`` calls it only with a final state
        s0, s1 = scopes(c.view), scopes(c.final)
        for e, s in s0.items():
            if e not in s1:
                self.met["W0 entry removed"] += 1
                assert e is not None  # an end the state holds; ``closed_by`` fails on None
                if not c.closed_by(e):
                    self.fail("W0/removed", c, f"the scope of {e} removed, its channel not closed")
            elif s1[e] != s:
                self.fail("W0/changed", c, f"the scope of {e} changed from {s} to {s1[e]}")
            else:
                self.met["W0 entry kept"] += 1
        new = [e for e in s1 if e not in s0]
        for e in new:
            self.met["W0 entry new"] += 1
            assert e is not None  # an end the state holds; ``closed_before`` fails on None
            if c.closed_before(e):
                self.fail("W0/new", c, f"a scope for {e}, whose channel an earlier commit closed")
            across = [a for a, f in c.dups if f == e]
            if not across:
                self.fail("W0/new", c, f"a scope for {e}, which no dup of this commit gave the service")
            elif not any(v in across and self.narrowed(r) == dual(e) and self.asked(c, v, q) == s1[e]
                         for v, _, q, r in introduced(c)):
                self.fail("W0/new", c, f"a scope {s1[e]} for {e} with no such narrowing result introduced with it")

    @staticmethod
    def narrowed(out: Any) -> str | None:
        return end((ok(out) or {}).get("ep"))

    @staticmethod
    def asked(c: Commit, via: str, q: dict) -> tuple | None:
        """The scope ``σ'`` a ``narrow(σ')`` read through ``via`` names."""
        parent = scopes(c.view).get(via)
        if q["op"] == "derive" or parent is None:
            return parent
        p = segments(q.get("prefix"))
        return ("/" + "/".join(p), q.get("mode", parent[1])) if p is not None else None

    def results(self, c: Commit) -> None:
        assert c.final is not None  # ``step`` calls it only with a final state
        s0, s1 = scopes(c.view), scopes(c.final)
        for via, k, q, out in introduced(c):
            scope, op = s0.get(via), q["op"]
            where = f"{op}({k}) through {via}"
            if op in ("narrow", "derive"):
                if outcome(out) != "ok":
                    self.met["W1 narrowing refused"] += 1
                    continue
                self.met["W1 narrowing"] += 1
                eb, want = self.narrowed(out), self.asked(c, via, q)
                if eb is None or (via, dual(eb)) not in c.dups:
                    self.fail("W1", c, f"{where}: {eb} is not the far end of a dup across {via} in this commit")
                elif want is None or s1.get(dual(eb)) != want:
                    self.fail("W1", c, f"{where}: recorded scope {s1.get(dual(eb))}, asked {want}")
                if scope is None or want is None or not below(want, scope):
                    self.fail("W1", c, f"{where}: {want} is not within the scope {scope} of {via}")
                if not c.call_read(via, k, lambda r: r == q):
                    self.fail("W1", c, f"{where}: no such call read")
            elif op == "attach":
                if outcome(out) != "ok":
                    continue
                self.met["W3 attachment"] += 1
                got = ok(out) or {}
                att = got.get("attachment") or {"scope": got, "resource": got.get("resource")}  # format 4's flat credential
                given = ((att.get("scope") or {}).get("prefix"), (att.get("scope") or {}).get("mode"))
                asked = (q.get("prefix", given[0]), q.get("mode", given[1]))
                if scope is None or not below(given, scope) or not below(given, asked):
                    self.fail("W3", c, f"{where}: an attachment for {given}, the end's scope {scope}")
                if att.get("resource") != c.view.get("resource"):
                    self.fail("W3", c, f"{where}: an attachment for another resource")
            elif op in LOCAL or op in MANAGEMENT:
                continue
            else:
                if op in UPLOAD and q.keys() >= {"path", "upload", "size", "sha256"}:
                    self.parts(c, where, scope, q, out)
                paths = [q.get(f) for f in (("from", "to") if op == "move" else ("path",))]
                if op in ("glob", "search") and "path" not in q and scope is not None:
                    paths = [scope[0]]
                allowed = scope is not None and all(inside(p, scope[0]) for p in paths) and (op not in CHANGES or scope[1] == "rw")
                if outcome(out) == "ok":
                    self.met["W2 operation"] += 1
                    if not allowed:
                        self.fail("W2", c, f"{where} on {q.get('path')!r} done, the end's scope {scope}")
                elif not allowed:
                    self.met["W2 operation refused by scope"] += 1
                    r = out.get("refused", "") if isinstance(out, dict) else ""
                    why = r.get("why", "") if isinstance(r, dict) else str(r).split(":")[0]
                    if why not in SCOPE_REFUSALS and not (why == "read_only" and inside(q.get("path"), (scope or ("",))[0])):
                        self.fail("W2/told", c, f"{where} on {q.get('path')!r}, outside the scope {scope}, refused {why!r}")
        for (via, k), v in record(c.final).items():  # an invocation started but unsettled: scoped too
            if v[0] == "intent" and (via, k) not in record(c.view) and v[1]["op"] not in (*LOCAL, *MANAGEMENT) \
                    and (via not in s0 or not inside(v[1].get("from" if v[1]["op"] == "move" else "path", s0[via][0]), s0[via][0])):
                self.fail("W2", c, f"{v[1]['op']}({k}) through {via} begun outside the scope {s0.get(via)}")

    def parts(self, c: Commit, where: str, scope: tuple | None, q: dict, out: Any) -> None:
        up = (c.view.get("driver"), c.view.get("resource"), (scope or ("",))[0], *(q[f] for f in ("path", "upload", "size", "sha256")))
        digest, at = self.uploads.get(up, (hashlib.sha256(), 0))
        said = ok(out) if outcome(out) == "ok" else None
        if said is None or q["op"] == "write_status":  # what the storage says of it
            told = next_part(out)
            stands = said["next"] if said else told if told is not None else at
            if stands > at:
                self.met["upload continued"] += 1
                self.uploads[up] = (None, stands)
        elif q["op"] == "write_cancel":
            self.uploads.pop(up, None)
        elif q["op"] == "write_part":
            self.met["part kept"] += 1
            data = base64.b64decode(q["data"])
            stop = q["offset"] + len(data)
            if not stop <= said["next"] <= q["size"]:
                self.fail("parts/kept", c, f"{where}: {len(data)} bytes at {q['offset']} of {q['size']}, next {said['next']}")
            if said["next"] == stop and q["offset"] in (0, at):  # the newest part; at 0, perhaps an upload begun again
                digest = hashlib.sha256() if q["offset"] == 0 else digest and digest.copy()
                if digest is not None:
                    digest.update(data)
                self.uploads[up] = (digest, stop)
        else:
            self.met["file ended"] += 1
            if at != q["size"] or said["size"] != q["size"] or digest is not None and digest.hexdigest() != q["sha256"]:
                self.fail("parts/whole", c, f"{where}: said to be whole, with {at} of {q['size']} bytes sent, or not those announced")
