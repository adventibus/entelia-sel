"""S3-compatible storage (H_W, SEL11; production.md C2): each resource is a bucket, optionally under
a key prefix, named by the Worker's configuration:

    backends: {storage: "entelia_workspace.s3:S3Storage"}
    s3:
      <resource>: {endpoint: URL, bucket: NAME, root: "users", region: "us-east-1",
                   access_key_env: VAR, secret_key_env: VAR}

The credentials come from the environment variables the configuration names, never from the
configuration, the program's state or a message. S3 has no links or mounts, so the physical target
of a path is its key. The key is checked again here, after normalization, against the scope prefix
the program already checked: the logical check is not the only one. Objects are written whole (a
PUT is atomic); "directories" are key prefixes.

**Declared facts** (workspace.md Part II §6): an ETag can recur (the same bytes give the same ETag), so no version is
a permanent fence; no deadline for a PUT in flight; no deduplication by ``call_id``. A conditional replace is a PUT
with ``If-Match`` (``If-None-Match: *`` for absent), carrying the request's ``call_id`` as the object metadata
``entelia-call`` (``proof``). A conditional delete is not offered (``conditional_delete``: not every store honours
``If-Match`` on DELETE), nor ``mkdir`` or ``move``.

**One attempt per call.** The client never repeats a request by itself: a PUT that timed out and was sent again could
land twice. **Failures** (README §3): a connection that was never made is ``NotSent``; a 4xx answer, or throttling,
is ``Rejected("unavailable")`` (the store said it did nothing); a timeout after sending or a 5xx is ``Unknown``."""

from __future__ import annotations

import builtins
import os
import posixpath
import tempfile
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterator

from .backend import Conflict, Done, NotSent, OutOfScope, Rejected, Unknown

TAG = "entelia-call"


def _scoped(prefix: str, path: str) -> str:
    """``path`` normalized, inside ``prefix``; else ``OutOfScope``."""
    if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
        raise OutOfScope(path)
    p = posixpath.normpath(path)
    p = "/" if p == "/" else p.rstrip("/")
    q = posixpath.normpath(prefix) if prefix != "/" else "/"
    if not (q == "/" or p == q or p.startswith(q.rstrip("/") + "/")):
        raise OutOfScope(path)
    return p


def _failure(e: Exception) -> Exception | None:
    """What a failure of the service says (README §3); None for an answer about the object, handled by the caller."""
    from botocore.exceptions import BotoCoreError, ClientError, ConnectTimeoutError, EndpointConnectionError
    if isinstance(e, ClientError):
        status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        code = e.response.get("Error", {}).get("Code")
        if code in ("SlowDown", "Throttling", "RequestLimitExceeded") or 400 <= status < 500:
            return Rejected("unavailable")
        return Unknown(f"{code}: {status}") if status >= 500 or code == "RequestTimeout" else None
    if isinstance(e, (EndpointConnectionError, ConnectTimeoutError)):
        return NotSent(str(e))
    return Unknown(str(e)) if isinstance(e, BotoCoreError) else None


def _guarded(method: Any) -> Any:
    def call(self: Any, *a: Any) -> Any:
        try:
            return method(self, *a)
        except (OutOfScope, NotSent, Rejected, Unknown):
            raise
        except Exception as e:  # noqa: BLE001
            said = _failure(e)
            if said is not None:
                raise said from None
            raise
    return call


class S3Storage:
    versions_return = True          # the same bytes give the same ETag
    proof = True                    # object metadata ``entelia-call``
    covers = "conditional_writers"
    effect_deadline_ms = None
    deduplicates = False
    conditional_delete = False
    move = "none"
    kind = "s3/v1"
    connections = ("copy",)
    search = False                  # no search the store offers: a walk of GETs is not one

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.targets = dict(cfg.get("s3") or {})
        self._clients: dict[str, Any] = {}

    def serves(self, resource: str) -> bool:
        return resource in self.targets

    def _target(self, resource: str) -> tuple[Any, str, str]:
        t = self.targets.get(resource)
        if t is None:
            raise OutOfScope(f"no storage for {resource!r}")
        client = self._clients.get(resource)
        if client is None:
            import boto3  # the optional dependency: entelia-workspace[s3]
            from botocore.config import Config
            client = boto3.client(
                "s3", endpoint_url=t.get("endpoint"), region_name=t.get("region", "us-east-1"),
                aws_access_key_id=os.environ.get(t["access_key_env"]) if "access_key_env" in t else None,
                aws_secret_access_key=os.environ.get(t["secret_key_env"]) if "secret_key_env" in t else None,
                config=Config(s3={"addressing_style": "path"}, retries={"total_max_attempts": 1, "mode": "standard"}))
            self._clients[resource] = client
        return client, t["bucket"], t.get("root", "").strip("/")

    def _key(self, root: str, path: str) -> str:
        rel = path.lstrip("/")
        return f"{root}/{rel}" if root and rel else (root or rel)

    def _missing(self, e: Exception) -> bool:
        code = getattr(e, "response", {}).get("Error", {}).get("Code")
        return code in ("NoSuchKey", "404", "NotFound")

    def read(self, resource: str, prefix: str, path: str) -> str | None:
        body = self.read_bytes(resource, prefix, path)
        try:
            return body.decode() if body is not None else None
        except UnicodeDecodeError:
            return None

    @_guarded
    def read_bytes(self, resource: str, prefix: str, path: str) -> bytes | None:
        return self._get(resource, prefix, path)

    @_guarded
    def read_range(self, resource: str, prefix: str, path: str, offset: int, length: int) -> bytes | None:
        return self._get(resource, prefix, path, Range=f"bytes={offset}-{offset + length - 1}")

    @_guarded
    def read_version(self, resource: str, prefix: str, path: str, offset: int, length: int) -> tuple[bytes, int, str] | None:
        """The bytes, the size and the ETag of one answer of the store. A range past the end (S3 refuses it) or of no
        bytes is asked as a HEAD, whose size and ETag are then of one answer too."""
        if length:
            try:
                got = self._object(resource, prefix, path, Range=f"bytes={offset}-{offset + length - 1}")
            except Exception as e:  # noqa: BLE001 — botocore's ClientError, by its code
                if getattr(e, "response", {}).get("Error", {}).get("Code") != "InvalidRange":
                    raise
            else:
                if got is None:
                    return None
                size = int(got["ContentRange"].rpartition("/")[2]) if got.get("ContentRange") else got["ContentLength"]
                return got["Body"].read(), size, got["ETag"].strip('"')
        head = self._head(resource, prefix, path)
        return None if head is None else (b"", head["ContentLength"], head["ETag"].strip('"'))

    def _head(self, resource: str, prefix: str, path: str) -> dict | None:
        client, bucket, root = self._target(resource)
        key = self._key(root, _scoped(prefix, path))
        if not key:
            return None
        try:
            return client.head_object(Bucket=bucket, Key=key)
        except Exception as e:  # noqa: BLE001
            if self._missing(e):
                return None
            raise

    def _get(self, resource: str, prefix: str, path: str, **ranged: str) -> bytes | None:
        got = self._object(resource, prefix, path, **ranged)
        return None if got is None else got["Body"].read()

    def _object(self, resource: str, prefix: str, path: str, **ranged: str) -> dict | None:
        client, bucket, root = self._target(resource)
        key = self._key(root, _scoped(prefix, path))
        try:
            return client.get_object(Bucket=bucket, Key=key, **ranged)
        except Exception as e:  # noqa: BLE001 — botocore's ClientError, by its code
            if self._missing(e):
                return None
            raise

    @_guarded
    def write(self, resource: str, prefix: str, path: str, data: str | bytes) -> str | None:
        client, bucket, root = self._target(resource)
        p = _scoped(prefix, path)
        if p == "/":
            raise OutOfScope(path)
        out = client.put_object(Bucket=bucket, Key=self._key(root, p), Body=data.encode() if isinstance(data, str) else data)
        return out["ETag"].strip('"') if out.get("ETag") else None

    @_guarded
    def create(self, resource: str, prefix: str, path: str, data: str | bytes) -> bool:
        """Atomic create-if-absent: a conditional PUT (``If-None-Match: *``); a name that exists
        is a retry if it holds exactly ``data``."""
        data = data.encode() if isinstance(data, str) else data
        return self._put_new(resource, prefix, path, data) or self.read_bytes(resource, prefix, path) == data

    @_guarded
    def replace_if(self, resource: str, prefix: str, path: str, expected: str | None, data: bytes, tag: str) -> Done | Conflict:
        """A PUT with ``If-Match`` the expected ETag, or ``If-None-Match: *`` for absent; 412 is a conflict."""
        client, bucket, root = self._target(resource)
        p = _scoped(prefix, path)
        if p == "/":
            raise OutOfScope(path)
        cond = {"IfNoneMatch": "*"} if expected is None else {"IfMatch": f'"{expected}"'}
        try:
            out = client.put_object(Bucket=bucket, Key=self._key(root, p), Body=data, Metadata={TAG: tag}, **cond)
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "response", {}).get("Error", {}).get("Code")
            if code not in ("PreconditionFailed", "412", "ConditionalRequestConflict", "NoSuchKey"):
                raise
            head = self._head(resource, prefix, path)
            return Conflict(None if head is None else head["ETag"].strip('"'))
        return Done(out["ETag"].strip('"'))

    @_guarded
    def tag_of(self, resource: str, prefix: str, path: str) -> str | None:
        head = self._head(resource, prefix, path)
        return None if head is None else (head.get("Metadata") or {}).get(TAG)

    def _put_new(self, resource: str, prefix: str, path: str, body: Any) -> bool:
        client, bucket, root = self._target(resource)
        p = _scoped(prefix, path)
        if p == "/":
            raise OutOfScope(path)
        try:
            client.put_object(Bucket=bucket, Key=self._key(root, p), Body=body, IfNoneMatch="*")
            return True
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "response", {}).get("Error", {}).get("Code")
            if code not in ("PreconditionFailed", "412", "ConditionalRequestConflict"):
                raise
        return False

    def _children(self, client: Any, bucket: str, key: str) -> list[str]:
        base = f"{key}/" if key else ""
        names: set[str] = set()
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=base, Delimiter="/"):
            names |= {c["Prefix"][len(base):].rstrip("/") for c in page.get("CommonPrefixes", [])}
            names |= {o["Key"][len(base):] for o in page.get("Contents", []) if o["Key"] != base}
        return sorted(n for n in names if n)

    @_guarded
    def list(self, resource: str, prefix: str, path: str) -> list[str]:
        client, bucket, root = self._target(resource)
        return self._children(client, bucket, self._key(root, _scoped(prefix, path)))

    @_guarded
    def stat(self, resource: str, prefix: str, path: str) -> dict | None:
        client, bucket, root = self._target(resource)
        key = self._key(root, _scoped(prefix, path))
        if key:
            try:
                head = client.head_object(Bucket=bucket, Key=key)
                return {"kind": "file", "size": head["ContentLength"], "version": head["ETag"].strip('"')}
            except Exception as e:  # noqa: BLE001
                if not self._missing(e):
                    raise
        out = client.list_objects_v2(Bucket=bucket, Prefix=f"{key}/" if key else "", MaxKeys=1)
        return {"kind": "dir"} if out.get("KeyCount", 0) or not key else None

    @_guarded
    def delete(self, resource: str, prefix: str, path: str) -> bool:
        """Deletes a file (an object); a directory or nothing is not deleted."""
        st = self.stat(resource, prefix, path)
        if st is None or st["kind"] != "file":
            return False
        client, bucket, root = self._target(resource)
        client.delete_object(Bucket=bucket, Key=self._key(root, _scoped(prefix, path)))
        return True

    # ---- files in parts (parts.py) ---------------------------------------------------------------------

    @_guarded
    def place(self, resource: str, prefix: str, path: str, chunks: Iterator[bytes], exclusive: bool, stage: str) -> bool:
        """One PUT, which is atomic and leaves nothing behind when it is cut off (an S3 multipart upload
        would: its parts stay until someone aborts it). S3 joins no objects below 5 MiB, so the whole
        goes through this Worker, above 8 MiB through a temporary file of its own. S3 takes at most 5 GiB
        in one PUT."""
        with tempfile.SpooledTemporaryFile(max_size=8 << 20) as f:
            for data in chunks:
                f.write(data)
            f.seek(0)
            if exclusive:
                return self._put_new(resource, prefix, path, f)
            client, bucket, root = self._target(resource)
            p = _scoped(prefix, path)
            if p == "/":
                raise OutOfScope(path)
            client.put_object(Bucket=bucket, Key=self._key(root, p), Body=f)
            return True

    def _below(self, resource: str, path: str) -> tuple[Any, str, str, builtins.list[tuple[dict, datetime]]]:  # ``list`` is the method above
        """The objects below ``path``, each with the service's time when it was listed."""
        client, bucket, root = self._target(resource)
        base = self._key(root, _scoped("/", path)) + "/"
        out: builtins.list[tuple[dict, datetime]] = []
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=base):
            said = page["ResponseMetadata"]["HTTPHeaders"].get("date")
            now = parsedate_to_datetime(said) if said else datetime.now(timezone.utc)
            out += [(o, now) for o in page.get("Contents", [])]
        return client, bucket, base, out

    @_guarded
    def tree(self, resource: str, path: str) -> builtins.list[tuple[str, int, float]]:
        _, _, base, found = self._below(resource, path)
        return [(o["Key"][len(base):], o["Size"], (now - o["LastModified"]).total_seconds()) for o, now in found]

    @_guarded
    def remove(self, resource: str, path: str) -> None:
        client, bucket, _, found = self._below(resource, path)
        for o, _ in found:
            client.delete_object(Bucket=bucket, Key=o["Key"])
