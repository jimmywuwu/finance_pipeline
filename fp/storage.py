"""Object storage: a local directory or an S3 bucket (SeaweedFS on dataplatform). Keys always use '/'."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


class Store:
    def exists(self, key: str) -> bool: ...
    def put(self, key: str, data: bytes, *, overwrite: bool = False) -> bool: ...
    def get(self, key: str) -> bytes: ...
    def list(self, prefix: str) -> list[str]: ...
    def delete(self, key: str) -> None: ...  # a missing key is not an error
    def uri(self, key: str) -> str: ...


class LocalStore(Store):
    def __init__(self, root: str):
        self.root = Path(root).resolve()

    def _p(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents and p != self.root:
            raise ValueError(f"key escapes store: {key}")
        return p

    def exists(self, key):
        return self._p(key).exists()

    def put(self, key, data, *, overwrite=False):
        p = self._p(key)
        if p.exists() and not overwrite:
            return False
        p.parent.mkdir(parents=True, exist_ok=True)
        # write-then-rename so a crash never leaves a half-written object behind
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".tmp-")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
        return True

    def get(self, key):
        return self._p(key).read_bytes()

    def delete(self, key):
        self._p(key).unlink(missing_ok=True)

    def list(self, prefix):
        base = self._p(prefix) if prefix else self.root
        if base.is_file():
            return [prefix]
        if not base.exists():
            return []
        return sorted(str(p.relative_to(self.root)).replace(os.sep, "/") for p in base.rglob("*") if p.is_file() and not p.name.startswith(".tmp-"))

    def uri(self, key):
        return str(self._p(key))


class S3Store(Store):
    def __init__(self, url: str, endpoint: str | None):
        import boto3  # only needed on S3

        rest = url[len("s3://"):]
        self.bucket, _, prefix = rest.partition("/")
        self.prefix = prefix.strip("/")
        self.endpoint = endpoint
        self.s3 = boto3.client("s3", endpoint_url=endpoint)

    def _k(self, key):
        return f"{self.prefix}/{key}" if self.prefix else key

    def exists(self, key):
        from botocore.exceptions import ClientError

        try:
            self.s3.head_object(Bucket=self.bucket, Key=self._k(key))
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    def put(self, key, data, *, overwrite=False):
        if not overwrite and self.exists(key):
            return False
        self.s3.put_object(Bucket=self.bucket, Key=self._k(key), Body=data)
        return True

    def get(self, key):
        return self.s3.get_object(Bucket=self.bucket, Key=self._k(key))["Body"].read()

    def delete(self, key):
        self.s3.delete_object(Bucket=self.bucket, Key=self._k(key))

    def list(self, prefix):
        out, strip = [], (len(self.prefix) + 1 if self.prefix else 0)
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=self._k(prefix)):
            out += [o["Key"][strip:] for o in page.get("Contents", [])]
        return sorted(out)

    def uri(self, key):
        return f"s3://{self.bucket}/{self._k(key)}"


def open_store(url: str, s3_endpoint: str | None = None) -> Store:
    return S3Store(url, s3_endpoint) if url.startswith("s3://") else LocalStore(url)
