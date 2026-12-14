"""A real MinIO server for S3 tests (production.md C2): set ``ENTELIA_MINIO_BIN`` to its binary
(MinIO ships source only; build it with ``go install github.com/minio/minio@latest``)."""

from __future__ import annotations

import os
import socket
import subprocess
import time

import pytest

MINIO = os.environ.get("ENTELIA_MINIO_BIN")


def free_port() -> int:
    """A TCP port on 127.0.0.1, free now, below the kernel's ephemeral range (32768 and up on
    Linux): a port bound later, after other processes start, is then never taken by one of their
    outgoing connections."""
    import random
    import socket
    for _ in range(200):
        port = random.randrange(20000, 32000)
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("no free port below the ephemeral range")


@pytest.fixture(scope="session")
def minio(tmp_path_factory):
    if not MINIO:
        pytest.skip("S3: set ENTELIA_MINIO_BIN to a MinIO server binary")
    port, d = free_port(), tmp_path_factory.mktemp("minio")
    env = {**os.environ, "MINIO_ROOT_USER": "entelia-test", "MINIO_ROOT_PASSWORD": "entelia-test-secret"}
    proc = subprocess.Popen([MINIO, "server", str(d), "--address", f"127.0.0.1:{port}", "--console-address",
                             f"127.0.0.1:{free_port()}", "--quiet"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    import boto3
    client = boto3.client("s3", endpoint_url=url, region_name="us-east-1", aws_access_key_id="entelia-test",
                          aws_secret_access_key="entelia-test-secret")
    for _ in range(100):
        try:
            client.create_bucket(Bucket="users")
            break
        except Exception:  # noqa: BLE001 — not up yet
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("MinIO did not start")
    os.environ["ENTELIA_TEST_S3_KEY"], os.environ["ENTELIA_TEST_S3_SECRET"] = "entelia-test", "entelia-test-secret"
    yield {"url": url, "proc": proc, "port": port}
    proc.kill()
    proc.wait()


def s3_storage(url: str, root: str = "", stamp: bool = False) -> object:
    """An adapter on resource ``users`` (``root`` in the bucket); ``stamp``: given its identity, as
    a deployment tool does, so that Workers serve it (entelia-workspace targets)."""
    from entelia_workspace.s3 import S3Storage
    from entelia_workspace import targets
    s = S3Storage({"s3": {"users": {"endpoint": url, "bucket": "users", "root": root,
                                    "access_key_env": "ENTELIA_TEST_S3_KEY",
                                    "secret_key_env": "ENTELIA_TEST_S3_SECRET"}}})
    if stamp:
        targets.stamp(s, "users")
    return s


