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
PUT is atomic); "directories" are key prefixes."""

from __future__ import annotations

import builtins
import os
import posixpath
import tempfile
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterator

from .backend import OutOfScope, Unavailable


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


def _unavailable(e: Exception) -> bool:
    """A failure of the service, not an answer about the object: connection, timeout, 5xx, throttling."""
    from botocore.exceptions import BotoCoreError, ClientError
    if isinstance(e, ClientError):
        status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        return status >= 500 or e.response.get("Error", {}).get("Code") in ("SlowDown", "Throttling", "RequestTimeout")
    return isinstance(e, BotoCoreError)


def _guarded(method: Any) -> Any:
    def call(self: Any, *a: Any) -> Any:
        try:
            return method(self, *a)
        except (OutOfScope, Unavailable):
            raise
        except Exception as e:  # noqa: BLE001
            if _unavailable(e):
                raise Unavailable(str(e)) from None
            raise
    return call


class S3Storage:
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
                config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3, "mode": "standard"}))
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
        """The version is the object's ETag, of the very answer that has the bytes. Nothing is asked for
        beyond the end, where S3 refuses a range."""
        st = self.stat(resource, prefix, path)
        if st is None or st["kind"] != "file":
            return None
        if offset >= st["size"] or not length:
            return b"", st["size"], st["version"]
        got = self._object(resource, prefix, path, Range=f"bytes={offset}-{offset + length - 1}")
        if got is None:
            return None
        return got["Body"].read(), int(got["ContentRange"].rpartition("/")[2]), got["ETag"].strip('"')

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
    def write(self, resource: str, prefix: str, path: str, data: str | bytes) -> None:
        client, bucket, root = self._target(resource)
        p = _scoped(prefix, path)
        if p == "/":
            raise OutOfScope(path)
        client.put_object(Bucket=bucket, Key=self._key(root, p), Body=data.encode() if isinstance(data, str) else data)

    @_guarded
    def create(self, resource: str, prefix: str, path: str, data: str | bytes) -> bool:
        """Atomic create-if-absent: a conditional PUT (``If-None-Match: *``); a name that exists
        is a retry if it holds exactly ``data``."""
        data = data.encode() if isinstance(data, str) else data
        return self._put_new(resource, prefix, path, data) or self.read_bytes(resource, prefix, path) == data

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
