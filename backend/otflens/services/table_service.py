"""Opening tables through connections, handle caching keyed by metadata identity, and freshness tracking."""

from __future__ import annotations

import base64
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from otflens.config import get_settings
from otflens.domain.models import ConnectionProfile, TableFormat
from otflens.errors import NotFound, PathNotAuthorized, UnsupportedFeature, ValidationFailed
from otflens.formats.iceberg.metadata import metadata_file_version
from otflens.observability import CACHE_EVENTS
from otflens.plugins.base import CatalogPlugin, TableHandle, get_registry
from otflens.storage.base import AuthorizedStorage
from otflens.storage.paths import authorize, normalize_uri

_LOCATION_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://|/|[A-Za-z]:[\\/])")


def make_table_ref(connection_id: int, ident: str) -> str:
    return f"{connection_id}~{base64.urlsafe_b64encode(ident.encode()).decode().rstrip('=')}"


def parse_table_ref(ref: str) -> tuple[int, str]:
    try:
        cid, _, enc = ref.partition("~")
        pad = "=" * (-len(enc) % 4)
        return int(cid), base64.urlsafe_b64decode(enc + pad).decode()
    except Exception as exc:  # noqa: BLE001
        raise ValidationFailed("Malformed table reference") from exc


def is_location(ident: str) -> bool:
    return bool(_LOCATION_RE.match(ident))


def scope_to_table(storage: AuthorizedStorage, handle: TableHandle, extra_allowed: list[str]) -> AuthorizedStorage:
    """Table-scoped authorisation: only the table location, its metadata directory and explicitly configured prefixes that do not
    contain the table (e.g. shared external data locations). A warehouse-wide prefix must never expose sibling tables."""
    from otflens.storage.paths import prefix_contains

    if handle.format == TableFormat.DELTA:
        location = handle.location  # type: ignore[attr-defined]
        prefixes = [location]
    else:
        location = handle.md.location  # type: ignore[attr-defined]
        prefixes = [location]
        if handle.md.metadata_location:  # type: ignore[attr-defined]
            prefixes.append(handle.md.metadata_location.rsplit("/", 1)[0])  # type: ignore[attr-defined]
    loc = normalize_uri(location)
    for p in extra_allowed:
        try:
            if not prefix_contains(normalize_uri(p), loc):
                prefixes.append(p)
        except Exception:  # noqa: BLE001 - malformed configured prefix grants nothing
            continue
    scoped = AuthorizedStorage(storage.backend, prefixes, max_download_bytes=storage.max_download_bytes)
    handle.storage = scoped  # type: ignore[attr-defined]
    return scoped


def open_handle(p: ConnectionProfile, resolve, ident: str, *, storage: AuthorizedStorage | None = None, catalog: CatalogPlugin | None = None,
                catalog_label: str | None = None) -> tuple[Any, AuthorizedStorage]:
    handle, base_storage = _open_handle(p, resolve, ident, storage=storage, catalog=catalog)
    return handle, scope_to_table(base_storage, handle, p.allowed_prefixes)


def _open_handle(p: ConnectionProfile, resolve, ident: str, *, storage: AuthorizedStorage | None = None, catalog: CatalogPlugin | None = None
                 ) -> tuple[Any, AuthorizedStorage]:
    """Open a table by catalog identifier (``ns.table``) or by storage location. Returns (handle, authorised storage)."""
    from otflens.services.connections import build_authorized_storage, build_catalog

    storage = storage or build_authorized_storage(p, resolve)
    reg = get_registry()
    plugin = reg.formats[TableFormat.ICEBERG]
    if is_location(ident):
        try:
            loc = authorize(ident, storage.allowed_prefixes)
        except PathNotAuthorized as exc:
            raise PathNotAuthorized(
                "This location is not covered by the connection's allowed storage prefixes",
                hint="Add a prefix containing the table to the connection (Connections > Allowed prefixes).",
            ) from exc
        det = reg.detect(storage, loc)
        if det is None:
            raise NotFound(f"No supported open table format found at {loc}", hint="Expected an Iceberg table directory, a *.metadata.json path or a Delta table with a _delta_log directory.")
        fmt_plugin = reg.formats[det.format]
        if fmt_plugin.status != "supported":
            raise UnsupportedFeature(
                f"{fmt_plugin.display_name} table detected at {loc}, but the {fmt_plugin.display_name} plugin is a contract-only extension in this build",
                hint="Metadata mapping into the shared domain model exists (see docs/PLUGINS.md); exploration UI/API is not implemented for this format yet.")
        handle = fmt_plugin.load_table(storage, det.location, metadata_location=det.metadata_location, ident=det.location)
        return handle, storage
    cat = catalog or build_catalog(p, resolve, storage)
    if cat is None:
        raise ValidationFailed("This connection has no catalog; open the table by its storage location instead")
    entry = cat.resolve_table(ident)
    if entry.format_hint and entry.format_hint != TableFormat.ICEBERG:
        fmt_plugin = reg.formats[entry.format_hint]
        if fmt_plugin.status != "supported" or not entry.table_location:
            raise UnsupportedFeature(
                f"{fmt_plugin.display_name} table detected in the catalog, but exploration is not implemented for this format yet",
                hint="This format is not yet available through the table service; no table metadata was opened.",
            )
        location = normalize_uri(entry.table_location)
        storage.allow(location)  # the catalog is the authority for where a registered table lives, as for Iceberg
        return fmt_plugin.load_table(storage, location, ident=ident), storage
    if not entry.metadata_location:
        raise NotFound(f"Catalog returned no metadata location for {ident}")
    if not p.catalog_type == "filesystem":
        storage.allow(entry.metadata_location.rsplit("/metadata/", 1)[0] if "/metadata/" in entry.metadata_location else entry.metadata_location.rsplit("/", 1)[0])
    handle = plugin.load_table(storage, entry.metadata_location.rsplit("/metadata/", 1)[0], metadata_location=entry.metadata_location, ident=ident)
    return handle, storage


def require_iceberg(handle: Any, feature: str = "This feature") -> None:
    """Iceberg-only services (manifests, snapshots, Iceberg planners and reports) must not receive another format's handle."""
    if handle.format != TableFormat.ICEBERG:
        raise UnsupportedFeature(
            f"{feature} is not available for {handle.format.value} tables",
            hint="Use the Delta Explorer for Delta Lake tables." if handle.format == TableFormat.DELTA else None,
        )


@dataclass
class CachedTable:
    handle: Any  # IcebergTableHandle | DeltaTableHandle
    storage: AuthorizedStorage
    profile: ConnectionProfile
    loaded_at: float = field(default_factory=time.time)
    last_checked_at: float = field(default_factory=time.time)
    last_refresh_ok_at: float = field(default_factory=time.time)


class HandleCache:
    def __init__(self, max_items: int = 32):
        self.items: OrderedDict[tuple[int, str], CachedTable] = OrderedDict()
        self.max = max_items
        self.lock = threading.Lock()

    def get(self, key: tuple[int, str]) -> CachedTable | None:
        with self.lock:
            item = self.items.get(key)
            if item:
                self.items.move_to_end(key)
            return item

    def put(self, key: tuple[int, str], item: CachedTable) -> None:
        with self.lock:
            self.items[key] = item
            self.items.move_to_end(key)
            while len(self.items) > self.max:
                self.items.popitem(last=False)

    def drop(self, key: tuple[int, str]) -> CachedTable | None:
        with self.lock:
            return self.items.pop(key, None)

    def clear(self) -> None:
        with self.lock:
            self.items.clear()


handle_cache = HandleCache()


def get_table(conn_id: int, p: ConnectionProfile, resolve, ident: str, *, force_reload: bool = False) -> CachedTable:
    key = (conn_id, ident)
    ttl = get_settings().cache_ttl_seconds
    cached = None if force_reload else handle_cache.get(key)
    if cached is not None and (time.time() - cached.loaded_at) < ttl * 12:  # metadata files are immutable; freshness is checked explicitly
        CACHE_EVENTS.labels("table_handle", "hit").inc()
        return cached
    CACHE_EVENTS.labels("table_handle", "miss").inc()
    handle, storage = open_handle(p, resolve, ident)
    item = CachedTable(handle=handle, storage=storage, profile=p)
    handle_cache.put(key, item)
    return item


def latest_metadata_location(p: ConnectionProfile, resolve, ident: str, cached: CachedTable) -> str:
    """Ask the catalog (or storage) what the *current* metadata file is, without loading the table."""
    from otflens.formats.iceberg.plugin import find_latest_metadata
    from otflens.services.connections import build_catalog

    if is_location(ident):
        loc = cached.handle.md.location
        found = find_latest_metadata(cached.storage, loc) if not ident.endswith(".metadata.json") else ident
        return found or (cached.handle.md.metadata_location or "")
    from otflens.services.connections import build_authorized_storage

    cat = build_catalog(p, resolve, build_authorized_storage(p, resolve))
    assert cat is not None
    return cat.resolve_table(ident).metadata_location or ""


def _delta_freshness(cached: CachedTable, ident: str) -> dict[str, Any]:
    from otflens.formats.delta import latest_version

    loaded = cached.handle.latest_version
    latest = latest_version(cached.storage, cached.handle.location)
    cached.last_checked_at = time.time()
    stale = latest is not None and latest > loaded

    def log_file(v: int | None) -> str | None:
        return None if v is None else f"{cached.handle.location}/_delta_log/{v:020d}.json"

    return {
        "loaded_metadata_location": log_file(loaded), "latest_metadata_location": log_file(latest), "stale": stale,
        "loaded_metadata_version": loaded, "latest_metadata_version": latest,
        "table_loaded_at_ms": int(cached.loaded_at * 1000), "last_checked_at_ms": int(cached.last_checked_at * 1000),
        "last_successful_refresh_at_ms": int(cached.last_refresh_ok_at * 1000), "cache_age_seconds": int(time.time() - cached.loaded_at),
        "cache_ttl_seconds": get_settings().cache_ttl_seconds,
        "catalog_refreshed_at_ms": int(cached.last_checked_at * 1000) if not is_location(ident) else None,
        "current_metadata_file": f"{loaded:020d}.json",
        "message": "A newer table version has been committed - refresh to load it." if stale else "Table log is current.",
    }


def freshness(conn_id: int, p: ConnectionProfile, resolve, ident: str) -> dict[str, Any]:
    cached = get_table(conn_id, p, resolve, ident)
    if cached.handle.format == TableFormat.DELTA:
        return _delta_freshness(cached, ident)
    latest = latest_metadata_location(p, resolve, ident, cached)
    cached.last_checked_at = time.time()
    loaded = cached.handle.md.metadata_location
    stale = bool(latest) and latest != loaded
    return {
        "loaded_metadata_location": loaded, "latest_metadata_location": latest, "stale": stale,
        "loaded_metadata_version": metadata_file_version(loaded or ""), "latest_metadata_version": metadata_file_version(latest or ""),
        "table_loaded_at_ms": int(cached.loaded_at * 1000), "last_checked_at_ms": int(cached.last_checked_at * 1000),
        "last_successful_refresh_at_ms": int(cached.last_refresh_ok_at * 1000), "cache_age_seconds": int(time.time() - cached.loaded_at),
        "cache_ttl_seconds": get_settings().cache_ttl_seconds,
        "catalog_refreshed_at_ms": int(cached.last_checked_at * 1000) if not is_location(ident) else None,
        "current_metadata_file": (loaded or "").rsplit("/", 1)[-1],
        "message": "A newer metadata version is available - refresh to load it." if stale else "Table metadata is current.",
    }


def refresh(conn_id: int, p: ConnectionProfile, resolve, ident: str) -> dict[str, Any]:
    from otflens import cache

    old = handle_cache.drop((conn_id, ident))
    if old is not None and old.handle.format == TableFormat.DELTA:
        item = get_table(conn_id, p, resolve, ident, force_reload=True)
        item.last_refresh_ok_at = time.time()
        return {"refreshed": True, "metadata_location": item.handle.table().metadata_location, "invalidated_cache_entries": 0,
                "changed": old.handle.latest_version != item.handle.latest_version}
    invalidated = 0
    if old and old.handle.md.metadata_location:
        invalidated = cache.invalidate_metadata(old.handle.md.metadata_location)
    item = get_table(conn_id, p, resolve, ident, force_reload=True)
    item.last_refresh_ok_at = time.time()
    return {"refreshed": True, "metadata_location": item.handle.md.metadata_location, "invalidated_cache_entries": invalidated,
            "changed": old is not None and old.handle.md.metadata_location != item.handle.md.metadata_location}
