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

import os
import posixpath
from typing import Any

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

    @_guarded
    def read(self, resource: str, prefix: str, path: str) -> str | None:
        client, bucket, root = self._target(resource)
        key = self._key(root, _scoped(prefix, path))
        try:
            body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
        except Exception as e:  # noqa: BLE001 — botocore's ClientError, by its code
            if self._missing(e):
                return None
            raise
        try:
            return body.decode()
        except UnicodeDecodeError:
            return None

    @_guarded
    def write(self, resource: str, prefix: str, path: str, text: str) -> None:
        client, bucket, root = self._target(resource)
        p = _scoped(prefix, path)
        if p == "/":
            raise OutOfScope(path)
        client.put_object(Bucket=bucket, Key=self._key(root, p), Body=text.encode())

    @_guarded
    def create(self, resource: str, prefix: str, path: str, text: str) -> bool:
        """Atomic create-if-absent: a conditional PUT (``If-None-Match: *``); a name that exists
        is a retry if it holds exactly ``text``."""
        client, bucket, root = self._target(resource)
        p = _scoped(prefix, path)
        if p == "/":
            raise OutOfScope(path)
        try:
            client.put_object(Bucket=bucket, Key=self._key(root, p), Body=text.encode(), IfNoneMatch="*")
            return True
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "response", {}).get("Error", {}).get("Code")
            if code not in ("PreconditionFailed", "412", "ConditionalRequestConflict"):
                raise
        return self.read(resource, prefix, path) == text

    @_guarded
    def export(self, resource: str, prefix: str, dest: str, max_bytes: int) -> int:
        """Copies every object under ``prefix`` into the directory ``dest`` (a Sandbox run's
        scratch copy, production.md C2): never a key outside the prefix, never a name that leaves
        ``dest``; at most ``max_bytes`` in all, else ``OutOfScope`` (nothing partial is used).
        Returns the bytes copied."""
        client, bucket, root = self._target(resource)
        key = self._key(root, _scoped(prefix, prefix))
        base = f"{key}/" if key else ""
        top = os.path.realpath(dest)
        total = 0
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=base):
            for o in page.get("Contents", []):
                rel = o["Key"][len(base):]
                target = os.path.realpath(os.path.join(top, rel))
                if not rel or not target.startswith(top + "/"):
                    raise OutOfScope(o["Key"])
                total += o["Size"]
                if total > max_bytes:
                    raise OutOfScope(f"the scope is over {max_bytes} bytes")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                client.download_file(bucket, o["Key"], target)
        return total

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
                return {"kind": "file", "size": head["ContentLength"]}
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
