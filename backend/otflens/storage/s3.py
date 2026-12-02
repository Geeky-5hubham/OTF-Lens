"""Amazon S3 / S3-compatible (MinIO, Ceph, R2...) storage plugin built on boto3 + s3fs."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    ReadTimeoutError,
)

from otflens.errors import (
    ObjectMissing,
    StorageAuthError,
    StorageError,
    StoragePermissionError,
)
from otflens.observability import STORAGE_ERRORS
from otflens.storage.base import ObjectInfo, StorageBackend
from otflens.storage.paths import split_uri

_AUTH_CODES = {"InvalidAccessKeyId", "SignatureDoesNotMatch", "ExpiredToken", "ExpiredTokenException", "InvalidToken", "TokenRefreshRequired", "AuthFailure"}
_PERM_CODES = {"AccessDenied", "AllAccessDisabled", "Forbidden", "403"}


def map_s3_error(exc: BaseException, uri: str = "") -> StorageError:
    """Translate boto/s3fs failures to actionable, secret-free errors."""
    if isinstance(exc, StorageError):
        return exc
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if code in ("ExpiredToken", "ExpiredTokenException"):
            return StorageAuthError(
                "Storage credentials have expired", hint="Refresh the temporary credentials or re-assume the IAM role."
            )
        if code in _AUTH_CODES:
            return StorageAuthError(
                "Storage authentication failed",
                hint="Verify the access key/secret (or role) and that the endpoint/region matches.",
            )
        if code in ("NoSuchBucket",):
            return ObjectMissing(f"Bucket does not exist or is not visible: {split_uri(uri)[1]}", hint="Check the bucket name, endpoint and region.")
        if code in ("404", "NoSuchKey", "NotFound"):
            return ObjectMissing(f"Object not found: {uri}")
        if code in _PERM_CODES or status == 403:
            return StoragePermissionError(
                "Access denied by storage", hint="Grant s3:GetObject and s3:ListBucket on the table location to this identity."
            )
        return StorageError(f"Storage request failed ({code or status})")
    if isinstance(exc, NoCredentialsError):
        return StorageAuthError(
            "No storage credentials found", hint="Configure access keys, an IAM role, or an AWS credential chain source."
        )
    if isinstance(exc, EndpointConnectionError | ConnectTimeoutError | ReadTimeoutError):
        return StorageError("Cannot reach the storage endpoint", hint="Check the endpoint URL, network and TLS settings.")
    if isinstance(exc, FileNotFoundError):
        return ObjectMissing(f"Object not found: {uri}")
    if isinstance(exc, PermissionError):
        return StoragePermissionError("Access denied by storage")
    return StorageError(f"Storage error: {type(exc).__name__}")


class S3Storage(StorageBackend):
    scheme = "s3"

    def __init__(self, *, endpoint_url: str | None = None, region: str | None = None, access_key: str | None = None,
                 secret_key: str | None = None, session_token: str | None = None, role_arn: str | None = None,
                 path_style: bool = False, verify_ssl: bool = True, profile: str | None = None,
                 connect_timeout: int = 5, read_timeout: int = 30):
        self.endpoint_url = endpoint_url
        cfg = Config(
            region_name=region, retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=connect_timeout, read_timeout=read_timeout,
            s3={"addressing_style": "path" if (path_style or endpoint_url) else "auto"},
        )
        session = boto3.session.Session(profile_name=profile) if profile else boto3.session.Session()
        kwargs: dict[str, Any] = {"config": cfg, "verify": verify_ssl}
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url
        if access_key and secret_key:
            kwargs.update(aws_access_key_id=access_key, aws_secret_access_key=secret_key)
            if session_token:
                kwargs["aws_session_token"] = session_token
        if role_arn:
            sts = session.client("sts", region_name=region)
            creds = sts.assume_role(RoleArn=role_arn, RoleSessionName="otflens")["Credentials"]
            kwargs.update(
                aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                aws_session_token=creds["SessionToken"],
            )
        self._kwargs = kwargs
        self._session = session
        self.client = session.client("s3", **kwargs)
        self._fs = None

    def _s3fs(self):
        if self._fs is None:
            import s3fs

            k = self._kwargs
            client_kwargs: dict[str, Any] = {}
            if self.endpoint_url:
                client_kwargs["endpoint_url"] = self.endpoint_url
            if k.get("config") and k["config"].region_name:
                client_kwargs["region_name"] = k["config"].region_name
            self._fs = s3fs.S3FileSystem(
                key=k.get("aws_access_key_id"), secret=k.get("aws_secret_access_key"), token=k.get("aws_session_token"),
                client_kwargs=client_kwargs, config_kwargs={"s3": {"addressing_style": "path"}} if self.endpoint_url else {},
                default_block_size=1024 * 1024, default_cache_type="readahead", use_listings_cache=False,
            )
        return self._fs

    @staticmethod
    def _bk(uri: str) -> tuple[str, str]:
        _, bucket, key = split_uri(uri)
        return bucket, key

    def stat(self, uri: str) -> ObjectInfo | None:
        bucket, key = self._bk(uri)
        try:
            r = self.client.head_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                return None
            STORAGE_ERRORS.labels("s3", code or "client").inc()
            raise map_s3_error(exc, uri) from exc
        except Exception as exc:
            raise map_s3_error(exc, uri) from exc
        return ObjectInfo(path=uri, size=r["ContentLength"], mtime_ms=int(r["LastModified"].timestamp() * 1000), etag=r.get("ETag"))

    def list(self, prefix: str, *, recursive: bool = True, limit: int | None = None) -> Iterator[ObjectInfo]:
        bucket, key = self._bk(prefix)
        if key and not key.endswith("/"):
            key += "/"
        paginator = self.client.get_paginator("list_objects_v2")
        kw: dict[str, Any] = {"Bucket": bucket, "Prefix": key, "PaginationConfig": {"PageSize": 1000}}
        if not recursive:
            kw["Delimiter"] = "/"
        n = 0
        try:
            for page in paginator.paginate(**kw):
                for o in page.get("Contents", []):
                    if o["Key"].endswith("/") and o["Size"] == 0:
                        continue
                    yield ObjectInfo(path=f"s3://{bucket}/{o['Key']}", size=o["Size"], mtime_ms=int(o["LastModified"].timestamp() * 1000), etag=o.get("ETag"))
                    n += 1
                    if limit and n >= limit:
                        return
        except Exception as exc:
            STORAGE_ERRORS.labels("s3", "list").inc()
            raise map_s3_error(exc, prefix) from exc

    def list_dirs(self, prefix: str) -> Sequence[str]:
        bucket, key = self._bk(prefix)
        if key and not key.endswith("/"):
            key += "/"
        out: list[str] = []
        try:
            for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=key, Delimiter="/"):
                out += [f"s3://{bucket}/{p['Prefix'].rstrip('/')}" for p in page.get("CommonPrefixes", [])]
        except Exception as exc:
            raise map_s3_error(exc, prefix) from exc
        return out

    def read_range(self, uri: str, offset: int, length: int) -> bytes:
        bucket, key = self._bk(uri)
        try:
            r = self.client.get_object(Bucket=bucket, Key=key, Range=f"bytes={offset}-{offset + length - 1}")
            return r["Body"].read()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "InvalidRange":
                return b""
            raise map_s3_error(exc, uri) from exc
        except Exception as exc:
            raise map_s3_error(exc, uri) from exc

    def open(self, uri: str):
        try:
            return self._s3fs().open(uri.replace("s3://", "", 1), "rb")
        except Exception as exc:
            raise map_s3_error(exc, uri) from exc

    def check_access(self, uri: str) -> dict:
        bucket, key = self._bk(uri)
        result: dict[str, Any] = {"bucket": bucket}
        try:
            self.client.head_bucket(Bucket=bucket)
            result["bucket_accessible"] = True
        except Exception as exc:
            raise map_s3_error(exc, uri) from exc
        try:
            next(iter(self.list(uri, limit=1)), None)
            result["list_allowed"] = True
        except StoragePermissionError:
            result["list_allowed"] = False
        return result
