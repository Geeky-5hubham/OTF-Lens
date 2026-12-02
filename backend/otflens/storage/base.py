"""Storage plugin contract plus the authorised wrapper used by every service."""

from __future__ import annotations

import abc
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from otflens.errors import SizeLimitExceeded
from otflens.observability import STORAGE_BYTES, STORAGE_READS
from otflens.storage.paths import authorize


@dataclass(slots=True)
class ObjectInfo:
    path: str  # canonical URI
    size: int
    mtime_ms: int | None = None
    etag: str | None = None
    is_dir: bool = False


class StorageBackend(abc.ABC):
    """Raw storage access. Never used directly by services - always wrapped in AuthorizedStorage."""

    scheme: str = ""

    @abc.abstractmethod
    def list(self, prefix: str, *, recursive: bool = True, limit: int | None = None) -> Iterator[ObjectInfo]: ...

    @abc.abstractmethod
    def stat(self, uri: str) -> ObjectInfo | None: ...

    @abc.abstractmethod
    def read_range(self, uri: str, offset: int, length: int) -> bytes: ...

    @abc.abstractmethod
    def open(self, uri: str):  # file-like, seekable
        ...

    def exists(self, uri: str) -> bool:
        return self.stat(uri) is not None

    def list_dirs(self, prefix: str) -> Sequence[str]:
        """Immediate child 'directories' (common prefixes) of ``prefix``."""
        seen: dict[str, None] = {}
        base = prefix.rstrip("/") + "/"
        for obj in self.list(prefix, recursive=True):
            rest = obj.path[len(base):] if obj.path.startswith(base) else ""
            if "/" in rest:
                seen[base + rest.split("/", 1)[0]] = None
        return list(seen)

    def check_access(self, uri: str) -> dict:
        """Connectivity probe used by the diagnostics. Returns a dict describing what worked."""
        info = self.stat(uri)
        return {"reachable": True, "exists": info is not None}


class AuthorizedStorage:
    """Restricts a backend to a set of authorised prefixes and applies size limits and metrics."""

    def __init__(self, backend: StorageBackend, allowed_prefixes: list[str], *, max_download_bytes: int = 256 * 1024 * 1024):
        self.backend = backend
        self.allowed_prefixes = [p for p in allowed_prefixes if p]
        self.max_download_bytes = max_download_bytes

    def allow(self, prefix: str) -> None:
        if prefix not in self.allowed_prefixes:
            self.allowed_prefixes.append(prefix)

    def authorize(self, uri: str) -> str:
        return authorize(uri, self.allowed_prefixes)

    def stat(self, uri: str) -> ObjectInfo | None:
        u = self.authorize(uri)
        STORAGE_READS.labels("stat", self.backend.scheme).inc()
        return self.backend.stat(u)

    def exists(self, uri: str) -> bool:
        return self.stat(uri) is not None

    def list(self, prefix: str, *, recursive: bool = True, limit: int | None = None) -> Iterator[ObjectInfo]:
        u = self.authorize(prefix)
        STORAGE_READS.labels("list", self.backend.scheme).inc()
        return self.backend.list(u, recursive=recursive, limit=limit)

    def list_dirs(self, prefix: str) -> Sequence[str]:
        u = self.authorize(prefix)
        STORAGE_READS.labels("list", self.backend.scheme).inc()
        return self.backend.list_dirs(u)

    def read_range(self, uri: str, offset: int, length: int) -> bytes:
        u = self.authorize(uri)
        if length > self.max_download_bytes:
            raise SizeLimitExceeded(f"Requested range of {length} bytes exceeds the configured limit")
        STORAGE_READS.labels("range", self.backend.scheme).inc()
        data = self.backend.read_range(u, offset, length)
        STORAGE_BYTES.labels(self.backend.scheme).inc(len(data))
        return data

    def read_all(self, uri: str, *, max_bytes: int | None = None) -> bytes:
        u = self.authorize(uri)
        limit = max_bytes if max_bytes is not None else self.max_download_bytes
        info = self.backend.stat(u)
        if info is not None and info.size > limit:
            raise SizeLimitExceeded(
                f"Object is {info.size} bytes which exceeds the limit of {limit} bytes",
                hint="Raise the maximum download size in Administration > Settings if this is intended.",
            )
        STORAGE_READS.labels("get", self.backend.scheme).inc()
        with self.backend.open(u) as fh:
            data = fh.read(limit + 1)
        if len(data) > limit:
            raise SizeLimitExceeded(f"Object exceeds the limit of {limit} bytes")
        STORAGE_BYTES.labels(self.backend.scheme).inc(len(data))
        return data

    def open(self, uri: str):
        u = self.authorize(uri)
        STORAGE_READS.labels("open", self.backend.scheme).inc()
        return self.backend.open(u)

    def stream(self, uri: str, chunk: int = 1024 * 1024) -> Iterator[bytes]:
        """Stream an object exactly as stored (download). Enforces the size limit up front."""
        u = self.authorize(uri)
        info = self.backend.stat(u)
        if info is not None and info.size > self.max_download_bytes:
            raise SizeLimitExceeded(
                f"Object is {info.size} bytes which exceeds the download limit of {self.max_download_bytes} bytes"
            )
        with self.backend.open(u) as fh:
            while True:
                buf = fh.read(chunk)
                if not buf:
                    break
                STORAGE_BYTES.labels(self.backend.scheme).inc(len(buf))
                yield buf
