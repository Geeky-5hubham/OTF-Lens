"""Local filesystem storage - used by Demo Mode, tests and path-only access to mounted volumes."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence

from otflens.errors import ObjectMissing, PathNotAuthorized
from otflens.storage.base import ObjectInfo, StorageBackend
from otflens.storage.paths import local_path_from_uri, local_to_uri, prefix_contains


class LocalStorage(StorageBackend):
    scheme = "file"

    def __init__(self, roots: list[str]):
        if not roots:
            raise PathNotAuthorized(
                "Local filesystem access is disabled",
                hint="Set OTFLENS_LOCAL_STORAGE_ROOTS to the directories that may be browsed.",
            )
        self.roots = [local_to_uri(r) for r in roots]

    def _path(self, uri: str) -> str:
        p = local_path_from_uri(uri)
        canon = local_to_uri(p)
        if not any(prefix_contains(r, canon) for r in self.roots):
            raise PathNotAuthorized("Local path is outside the configured local storage roots")
        return p

    def _info(self, full: str, st: os.stat_result | None = None) -> ObjectInfo:
        st = st or os.stat(full)
        return ObjectInfo(path=local_to_uri(full), size=st.st_size, mtime_ms=int(st.st_mtime * 1000), is_dir=os.path.isdir(full))

    def stat(self, uri: str) -> ObjectInfo | None:
        p = self._path(uri)
        return self._info(p) if os.path.isfile(p) else None

    def list(self, prefix: str, *, recursive: bool = True, limit: int | None = None) -> Iterator[ObjectInfo]:
        base = self._path(prefix)
        n = 0
        if not os.path.isdir(base):
            return
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            for fn in sorted(filenames):
                full = os.path.join(dirpath, fn)
                yield self._info(full)
                n += 1
                if limit and n >= limit:
                    return
            if not recursive:
                break

    def list_dirs(self, prefix: str) -> Sequence[str]:
        base = self._path(prefix)
        if not os.path.isdir(base):
            return []
        return [local_to_uri(os.path.join(base, d)) for d in sorted(os.listdir(base)) if os.path.isdir(os.path.join(base, d))]

    def read_range(self, uri: str, offset: int, length: int) -> bytes:
        p = self._path(uri)
        try:
            with open(p, "rb") as fh:
                fh.seek(offset)
                return fh.read(length)
        except FileNotFoundError as exc:
            raise ObjectMissing(f"Object not found: {uri}") from exc

    def open(self, uri: str):
        p = self._path(uri)
        try:
            return open(p, "rb")  # noqa: SIM115 - caller closes
        except FileNotFoundError as exc:
            raise ObjectMissing(f"Object not found: {uri}") from exc
