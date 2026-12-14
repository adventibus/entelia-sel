"""Materializing an attachment (the Workspace's credential ``{driver, resource, prefix, mode}``) in
a run's scratch directory, by the same Worker configuration as the Workspace's Workers (its
``storage`` and ``s3`` bindings; entelia-workspace's ``targets``). The Sandbox does not import the
Workspace package: packages meet only through their protocol and the configuration.

An attachment this Worker cannot materialize (an unknown driver or resource, a scope whose
physical directory leaves its resource, a key outside the prefix, a scope over the size limit, an
unreachable service) raises ``NotAttachable`` **before anything runs**: never an empty scratch in
its place."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any


class NotAttachable(Exception):
    pass


def filesystem_source(cfg: dict[str, Any], attached: dict) -> Path:
    """The scope's physical directory, if it is inside its resource."""
    dirs = cfg.get("storage") or {}
    if attached.get("resource") not in dirs:
        raise NotAttachable(f"no filesystem storage {attached.get('resource')!r} here")
    base = os.path.realpath(dirs[attached["resource"]])
    src = os.path.realpath(Path(base) / str(attached.get("prefix", "/")).lstrip("/"))
    if src != base and not src.startswith(base.rstrip("/") + "/"):
        raise NotAttachable("the scope's directory is outside its resource")
    return Path(src)


def _filesystem(cfg: dict[str, Any], attached: dict, dest: str, max_bytes: int) -> None:
    src = filesystem_source(cfg, attached)
    if not src.is_dir():
        return  # an empty scope: nothing written there yet
    total = sum(f.lstat().st_size for f in src.rglob("*") if not f.is_dir())
    if total > max_bytes:
        raise NotAttachable(f"the scope is over {max_bytes} bytes")
    shutil.copytree(src, dest, symlinks=True, dirs_exist_ok=True)


def _s3(cfg: dict[str, Any], attached: dict, dest: str, max_bytes: int) -> None:
    t = (cfg.get("s3") or {}).get(attached.get("resource"))
    if t is None:
        raise NotAttachable(f"no s3 storage {attached.get('resource')!r} here")
    try:
        import boto3
        from botocore.config import Config
    except ImportError as e:
        raise NotAttachable("the s3 driver needs entelia-sandbox[s3]") from e
    prefix = os.path.normpath("/" + str(attached.get("prefix", "/"))).lstrip("/")
    key = "/".join(p for p in (str(t.get("root", "")).strip("/"), prefix) if p)
    base = f"{key}/" if key else ""
    top = os.path.realpath(dest)
    try:
        client = boto3.client("s3", endpoint_url=t["endpoint"], region_name=t.get("region", "us-east-1"),
                              aws_access_key_id=os.environ.get(t["access_key_env"]),
                              aws_secret_access_key=os.environ.get(t["secret_key_env"]),
                              config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 2},
                                            connect_timeout=5, read_timeout=30))
        total = 0
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=t["bucket"], Prefix=base):
            for o in page.get("Contents", []):
                rel = o["Key"][len(base):]
                target = os.path.realpath(os.path.join(top, rel))
                if not rel or not target.startswith(top + "/"):
                    raise NotAttachable(f"a key leaves the scope: {o['Key']!r}")
                total += o["Size"]
                if total > max_bytes:
                    raise NotAttachable(f"the scope is over {max_bytes} bytes")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                client.download_file(t["bucket"], o["Key"], target)
    except NotAttachable:
        raise
    except Exception as e:  # noqa: BLE001 — the service failed: not attached, nothing runs
        raise NotAttachable(f"s3: {type(e).__name__}") from None


DRIVERS = {"filesystem": _filesystem, "s3": _s3}


def materialize(cfg: dict[str, Any], attached: dict, dest: str, max_bytes: int) -> None:
    driver = DRIVERS.get(attached.get("driver", "filesystem"))
    if driver is None:
        raise NotAttachable(f"no storage driver {attached.get('driver')!r} here")
    driver(cfg, attached, dest, max_bytes)
