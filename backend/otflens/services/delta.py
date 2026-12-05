"""Delta Lake analysis services: summary, history, file explorer, version comparison, analytics and storage comparison.

Everything is computed from the transaction log (and, where stated, an object listing). Nothing here modifies a table.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from otflens.errors import NotFound, ValidationFailed
from otflens.formats.delta import DeltaFile, DeltaTableHandle, diff_schemas
from otflens.storage.base import AuthorizedStorage
from otflens.storage.paths import join_uri, normalize_uri

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
MIB = 1024 * 1024
DEFAULT_TARGET_FILE_BYTES = 1024 * MIB  # Delta OPTIMIZE default
SIZE_BUCKETS = [(0, MIB, "< 1 MiB"), (MIB, 8 * MIB, "1-8 MiB"), (8 * MIB, 32 * MIB, "8-32 MiB"), (32 * MIB, 128 * MIB, "32-128 MiB"),
                (128 * MIB, 512 * MIB, "128-512 MiB"), (512 * MIB, 1024 * MIB, "512 MiB-1 GiB"), (1024 * MIB, None, "> 1 GiB")]
_INTERVAL = re.compile(r"^\s*(?:interval\s+)?(\d+(?:\.\d+)?)\s*(week|day|hour|minute|second|millisecond)s?\s*$", re.IGNORECASE)
_UNIT_HOURS = {"week": 168.0, "day": 24.0, "hour": 1.0, "minute": 1 / 60, "second": 1 / 3600, "millisecond": 1 / 3_600_000}
HIDDEN_PREFIXES = ("_", ".")


def parse_interval_hours(text: str | None) -> float | None:
    """Hours for Delta interval properties such as ``interval 7 days``; None when absent or not understood."""
    if not text:
        return None
    m = _INTERVAL.match(text)
    return float(m.group(1)) * _UNIT_HOURS[m.group(2).lower()] if m else None


def target_file_bytes(handle: DeltaTableHandle) -> int:
    raw = handle.config_at(handle.latest_version).get("delta.targetFileSize")
    if raw:
        m = re.fullmatch(r"\s*(\d+)\s*([kmg]?b?)?\s*", raw.lower())
        if m:
            return int(m.group(1)) * {"": 1, "b": 1, "k": 1024, "kb": 1024, "m": MIB, "mb": MIB, "g": 1024 * MIB, "gb": 1024 * MIB}.get(m.group(2) or "", 1)
    return DEFAULT_TARGET_FILE_BYTES


def partition_key(handle: DeltaTableHandle, f: DeltaFile) -> str:
    logical = handle.logical_partition(f)
    cols = handle.partition_columns[-1] or sorted(logical)
    return "/".join(f"{c}={'__NULL__' if logical.get(c) is None else logical[c]}" for c in cols) if logical else ""


def _iso(ms: int | None) -> str | None:
    return None if not ms else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms / 1000))


def overview_payload(table_ref: str, handle: DeltaTableHandle) -> dict[str, Any]:
    """Overview in the shape the shared table layout expects, so Delta tables open like any other table."""
    totals = handle.totals
    latest = handle.versions[-1]
    table = handle.table()
    return {
        "table_ref": table_ref, "table": table.model_dump(mode="json"),
        "counters": {
            "snapshots": len(handle.versions), "schemas": len(handle.schemas), "partition_specs": len(table.partition_specs), "sort_orders": 0, "refs": 0,
            "manifests": 0, "data_manifests": 0, "delete_manifests": 0, "data_files": totals.files, "delete_files": totals.dv_files,
            "total_bytes": totals.bytes, "total_records": totals.records if totals.files_without_records == 0 else None,
            "source": "transaction log (versions are Delta commits; delete_files counts files carrying deletion vectors)",
        },
        "current_snapshot": {"id": latest.version_id, "timestamp_ms": latest.timestamp_ms, "operation": latest.operation, "manifest_list": table.metadata_location or ""},
        "index_ready": True,
    }


# ----------------------------------------------------------------------------- summary
def summary(handle: DeltaTableHandle) -> dict[str, Any]:
    table = handle.table()
    latest = handle.versions[-1]
    protocol = handle.protocol
    totals = handle.totals
    reader_features = sorted(protocol.get("readerFeatures") or [])
    writer_features = sorted(protocol.get("writerFeatures") or [])
    cfg = table.properties
    checkpoints = handle.checkpoint_versions
    return {
        "table": table.model_dump(mode="json"),
        "protocol": {"min_reader_version": protocol.get("minReaderVersion"), "min_writer_version": protocol.get("minWriterVersion"),
                     "reader_features": reader_features, "writer_features": writer_features},
        "column_mapping_mode": handle.column_mapping_mode(),
        "partition_columns": handle.partition_columns[-1],
        "configuration": cfg,
        "retention": {"deleted_file_retention_hours": parse_interval_hours(cfg.get("delta.deletedFileRetentionDuration")),
                      "log_retention_hours": parse_interval_hours(cfg.get("delta.logRetentionDuration")),
                      "target_file_bytes": target_file_bytes(handle)},
        "counters": {
            "versions_loaded": len(handle.versions), "first_version": handle.first_version, "latest_version": handle.latest_version,
            "data_files": totals.files, "total_bytes": totals.bytes, "total_records": totals.records if totals.files_without_records == 0 else None,
            "records_complete": totals.files_without_records == 0, "files_without_row_counts": totals.files_without_records,
            "deletion_vector_files": totals.dv_files, "deleted_rows_in_vectors": totals.dv_rows, "tombstones": len(handle.tombstones),
            "schema_revisions": len(handle.schemas),
        },
        "log": {"checkpoint_versions": checkpoints[-10:], "latest_checkpoint": checkpoints[-1] if checkpoints else None,
                "commits_since_checkpoint": handle.latest_version - checkpoints[-1] if checkpoints else None,
                "history_complete": handle.history_complete, "history_note": handle.history_note, "loaded_from_checkpoint": handle.checkpoint_version},
        "current_version": {"id": latest.version_id, "timestamp_ms": latest.timestamp_ms, "operation": latest.operation},
    }


# ----------------------------------------------------------------------------- history
def list_versions(handle: DeltaTableHandle, offset: int, limit: int, operation: str | None = None) -> tuple[list[dict[str, Any]], int]:
    versions = list(reversed(handle.versions))
    if operation:
        versions = [v for v in versions if v.operation == operation]
    latest = str(handle.latest_version)
    items = []
    for v in versions[offset: offset + limit]:
        d = v.model_dump(mode="json")
        d["refs"] = []
        d["is_current"] = v.version_id == latest
        d["is_checkpoint"] = v.version_id == str(handle.checkpoint_version)
        items.append(d)
    return items, len(versions)


def _trim_action(action: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for kind, body in action.items():
        if isinstance(body, dict) and isinstance(body.get("stats"), str) and len(body["stats"]) > 400:
            body = {**body, "stats": body["stats"][:400] + "... (truncated)"}
        out[kind] = body
    return out


def version_detail(handle: DeltaTableHandle, version: str | int, *, file_limit: int = 100, action_limit: int = 100) -> dict[str, Any]:
    v = handle.resolve_version(version)
    info = next(x for x in handle.versions if x.version_id == str(v))
    actions = handle.commits[v]
    kinds: dict[str, int] = defaultdict(int)
    for a in actions:
        for k in a:
            kinds[k] += 1
    adds, removes = handle.changes_in(v)
    prev_schema = handle.schema_at(v - 1) if v > handle.first_version else None
    schema_changes = []
    if prev_schema is not None and handle.schema_at(v) is not prev_schema:
        schema_changes = [c.model_dump(mode="json") for c in diff_schemas(prev_schema, handle.schema_at(v), by_id=handle.column_mapping_mode() != "none", version_id=str(v))]
    config_changes = {}
    if v > handle.first_version:
        before, after = handle.config_at(v - 1), handle.config_at(v)
        config_changes = {k: {"old": before.get(k), "new": after.get(k)} for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)}
    return {
        "version": info.model_dump(mode="json"), "is_checkpoint": v == handle.checkpoint_version, "commit_info": handle.commit_info.get(v) or {},
        "action_counts": dict(kinds), "added_files": [f.to_dict() for f in adds[:file_limit]], "removed_files": [f.to_dict() for f in removes[:file_limit]],
        "added_total": len(adds), "removed_total": len(removes), "files_truncated": len(adds) > file_limit or len(removes) > file_limit,
        "schema_changes": schema_changes, "configuration_changes": config_changes,
        "protocol": handle.protocol_at(v), "raw_actions": [_trim_action(a) for a in actions[:action_limit]], "raw_actions_truncated": len(actions) > action_limit,
    }


def schema_view(handle: DeltaTableHandle) -> dict[str, Any]:
    return {
        "current_schema_id": len(handle.schemas) - 1, "items": [{**s.model_dump(mode="json"), "introduced_in_version": handle.schema_versions[i],
                                                               "partition_columns": handle.partition_columns[i]} for i, s in enumerate(handle.schemas)],
        "history": [c.model_dump(mode="json") for c in handle.schema_history()], "column_mapping_mode": handle.column_mapping_mode(),
        "note": ("Without column mapping Delta has no stable field ids: renames appear as a drop plus an add, and field ids here are positional."
                 if handle.column_mapping_mode() == "none" else None),
    }


# ----------------------------------------------------------------------------- files
_FILE_SORT = {
    "path": lambda f: f.path, "size": lambda f: f.size or 0, "records": lambda f: f.num_records if f.num_records is not None else -1,
    "version": lambda f: f.first_version or 0, "deleted_rows": lambda f: f.dv.cardinality if f.dv else 0, "modified": lambda f: f.modification_time or 0,
}


def files(handle: DeltaTableHandle, *, version: str | int | None = None, path_contains: str | None = None, partition_contains: str | None = None,
          min_size: int | None = None, max_size: int | None = None, has_dv: bool | None = None, has_stats: bool | None = None,
          added_in_version: int | None = None, sort: str = "path", desc: bool = False, offset: int = 0, limit: int = 100, group_by: str | None = None,
          with_stats: bool = False, status: str = "active") -> dict[str, Any]:
    if status not in ("active", "removed", "all"):
        raise ValidationFailed(f"Unsupported status '{status}'", hint="Use active, removed or all")
    v = handle.resolve_version(version)
    live, tombstones = handle.state_at(v)
    removed_added: dict[str, int | None] = {}
    if status != "active" and tombstones:
        first_seen = {p: spans[0][0] for p, spans in handle.lifecycle().items() if spans}
        removed_added = {p: first_seen.get(p) for p in tombstones}
    rows = ([] if status == "removed" else list(live.values())) + ([] if status == "active" else list(tombstones.values()))
    tomb_paths = set(tombstones) if status != "active" else set()

    def added(f: DeltaFile) -> int | None:
        return removed_added.get(f.path) if f.path in tomb_paths else f.first_version

    needle = path_contains.lower() if path_contains else None
    part_needle = partition_contains.lower() if partition_contains else None
    selected = []
    for f in rows:
        if needle and needle not in f.path.lower():
            continue
        if min_size is not None and (f.size or 0) < min_size:
            continue
        if max_size is not None and (f.size or 0) > max_size:
            continue
        if has_dv is not None and (f.dv is not None) != has_dv:
            continue
        if has_stats is not None and (f.stats is not None) != has_stats:
            continue
        if added_in_version is not None and added(f) != added_in_version:
            continue
        if part_needle and part_needle not in partition_key(handle, f).lower():
            continue
        selected.append(f)
    if group_by:
        keyers = {"partition": lambda f: partition_key(handle, f) or "(unpartitioned)", "version": lambda f: str(added(f)), "deletion_vector": lambda f: "with deletion vector" if f.dv else "none"}
        if group_by not in keyers:
            raise ValidationFailed(f"Unsupported grouping '{group_by}'", hint=f"Use one of {sorted(keyers)}")
        groups: dict[str, dict[str, Any]] = {}
        for f in selected:
            g = groups.setdefault(keyers[group_by](f), {"key": keyers[group_by](f), "files": 0, "bytes": 0, "records": 0})
            g["files"] += 1
            g["bytes"] += f.size or 0
            g["records"] += f.logical_records or 0
        sort_field = sort if sort in ("files", "bytes", "records") else "key"
        out = sorted(groups.values(), key=lambda g: g[sort_field], reverse=desc)
        for g in out:
            g["avg"] = int(g["bytes"] / g["files"]) if g["files"] else 0
        return {"items": out[offset: offset + limit], "total": len(out), "offset": offset, "limit": limit, "version": str(v), "grouped_by": group_by}
    key = _FILE_SORT.get(sort)
    if key is None:
        raise ValidationFailed(f"Unsupported sort '{sort}'", hint=f"Use one of {sorted(_FILE_SORT)}")
    if sort == "version":
        key = lambda f: added(f) or 0  # noqa: E731
    selected.sort(key=key, reverse=desc)
    items = []
    for f in selected[offset: offset + limit]:
        d = f.to_dict(with_stats=with_stats)
        d["partition"] = handle.logical_partition(f)
        d["partition_key"] = partition_key(handle, f)
        d["status"] = "removed" if f.path in tomb_paths else "active"
        if d["status"] == "removed":
            d["version_added"] = added(f)
            d["removed_in_version"] = f.version
        items.append(d)
    return {"items": items, "total": len(selected), "offset": offset, "limit": limit, "version": str(v)}


def _find_file(handle: DeltaTableHandle, path: str) -> tuple[DeltaFile | None, bool]:
    live = handle.live
    for key in (path,):
        if key in live:
            return live[key], True
    for f in live.values():
        if f.uri == path:
            return f, True
    for key, f in handle.tombstones.items():
        if key == path or f.uri == path:
            return f, False
    return None, False


def resolve_file_uri(handle: DeltaTableHandle, path: str) -> str:
    """Storage URI for a file given as a log path or a full URI; unknown paths pass through to be authorised (and rejected) by storage."""
    f, _ = _find_file(handle, path)
    return f.uri if f else path


def file_detail(handle: DeltaTableHandle, path: str, storage: AuthorizedStorage | None) -> dict[str, Any]:
    f, is_live = _find_file(handle, path)
    history = []
    target = f.path if f else path
    for v in sorted(handle.commits):
        for a in handle.commits[v]:
            for kind in ("add", "remove"):
                body = a.get(kind)
                if isinstance(body, dict) and body.get("path") == target:
                    history.append({"version": v, "action": kind, "timestamp_ms": next((x.timestamp_ms for x in handle.versions if x.version_id == str(v)), None),
                                    "operation": (handle.commit_info.get(v) or {}).get("operation"), "size_bytes": body.get("size"),
                                    "data_change": body.get("dataChange"), "deletion_vector": body.get("deletionVector")})
    if f is None and not history:
        raise NotFound("No add or remove action in the loaded log references this path")
    out: dict[str, Any] = {"path": target, "state": "live" if is_live else ("removed" if f else "unknown"), "history": history}
    if f is not None:
        out["file"] = {**f.to_dict(with_stats=True), "partition": handle.logical_partition(f)}
        if storage is not None:
            try:
                info = storage.stat(f.uri)
                out["storage"] = {"exists": info is not None, "size_bytes": info.size if info else None,
                                  "size_matches_log": (info.size == f.size) if info and f.size is not None else None, "mtime_ms": info.mtime_ms if info else None}
            except Exception as exc:  # noqa: BLE001 - reported to the user, never hidden
                out["storage"] = {"error": getattr(exc, "message", type(exc).__name__)}
    return out


# ----------------------------------------------------------------------------- deletion vectors
def deletion_vectors(handle: DeltaTableHandle, version: str | int | None = None, limit: int = 200) -> dict[str, Any]:
    v = handle.resolve_version(version)
    dv_files = [f for f in handle.state_at(v)[0].values() if f.dv is not None]
    dv_files.sort(key=lambda f: -(f.dv.cardinality if f.dv else 0))
    return {
        "version": str(v), "files_with_vectors": len(dv_files), "deleted_rows": sum(f.dv.cardinality for f in dv_files if f.dv),
        "items": [{**f.to_dict(), "partition": handle.logical_partition(f), "location": f.dv.resolve_path(handle.location) if f.dv else None,
                   "storage_type": {"u": "file (relative)", "p": "file (absolute)", "i": "inline"}.get(f.dv.storage_type) if f.dv else None} for f in dv_files[:limit]],
        "truncated": len(dv_files) > limit,
    }


def inspect_deletion_vector(handle: DeltaTableHandle, path: str, version: str | None = None) -> dict[str, Any]:
    f, _ = _vector_file_at(handle, path, version)
    assert f.dv is not None
    from otflens.errors import OtfLensError

    out: dict[str, Any] = {"path": f.path, "live": f.path in handle.live, "descriptor": f.dv.to_dict(), "num_records": f.num_records}
    try:
        dec = handle.read_dv(f)
        out["decoded"] = {"cardinality": dec.cardinality, "max_position": dec.max_position, "ranges": [list(r) for r in dec.ranges], "crc_valid": dec.crc_valid,
                          "size_valid": dec.size_valid, "cardinality_matches": dec.cardinality_matches, "max_row_index_matches": dec.max_row_index_matches, "healthy": dec.healthy}
    except OtfLensError as exc:
        out["error"] = {"code": exc.code, "message": exc.message, "hint": exc.hint}
    except Exception as exc:  # noqa: BLE001 - e.g. an unreadable or missing bitmap file
        out["error"] = {"code": "unreadable", "message": f"{type(exc).__name__}: {str(exc)[:200]}"}
    return out


def _vector_file_at(handle: DeltaTableHandle, path: str, version: str | None) -> tuple[DeltaFile, int]:
    v = handle.resolve_version(version)
    live = handle.state_at(v)[0]
    f = live.get(path) or next((item for item in live.values() if item.uri == path), None)
    if f is None or f.dv is None:
        raise NotFound("This data file has no active deletion vector at the selected version")
    return f, v


def deletion_vector_bytes(handle: DeltaTableHandle, storage: AuthorizedStorage, path: str, version: str | None = None) -> dict[str, Any]:
    from otflens.readers.delta_dv import z85_decode

    f, v = _vector_file_at(handle, path, version)
    assert f.dv is not None
    location = f.dv.resolve_path(handle.location)
    if location is None:
        data = z85_decode(f.dv.path_or_inline)[:f.dv.size_in_bytes]
        size = len(data)
        kind = "inline bitmap payload"
    else:
        info = storage.stat(location)
        if info is None:
            raise NotFound("Deletion vector file is missing from storage")
        size = info.size
        data = storage.read_range(location, 0, min(size, 4096, storage.max_download_bytes)) if size else b""
        kind = "file"
    return {"version": str(v), "location": location, "kind": kind, "size_bytes": size,
            "hex": data[:4096].hex(), "shown_bytes": min(len(data), 4096), "truncated": size > min(len(data), 4096)}


def deletion_vector_rows(handle: DeltaTableHandle, storage: AuthorizedStorage, path: str, version: str | None = None) -> dict[str, Any]:
    from otflens.config import get_settings
    from otflens.errors import MalformedFile
    from otflens.readers.delta_dv import read_deletion_vector
    from otflens.readers.parquet import MAX_SCAN_ROWS, ParquetReader, jsonable

    f, v = _vector_file_at(handle, path, version)
    assert f.dv is not None
    row_limit = min(50, get_settings().max_row_preview)
    decoded = read_deletion_vector(f.dv, handle.location, storage, max_ranges=row_limit)
    if not decoded.healthy:
        raise MalformedFile("Deletion vector failed integrity checks; deleted rows cannot be reliably identified")
    positions: list[int] = []
    for start, end in decoded.ranges:
        positions.extend(range(start, min(end + 1, start + row_limit - len(positions))))
        if len(positions) == row_limit:
            break
    pf, fh = ParquetReader()._open(storage, f.uri)
    try:
        if decoded.max_position is not None and decoded.max_position >= pf.metadata.num_rows:
            raise MalformedFile("Deletion vector references a row beyond the end of the Parquet file")
        mapping = {physical: logical for logical, physical in handle.physical_columns(v).items()}

        def logical_values(value: Any, physical_prefix: str = "") -> Any:
            if not isinstance(value, dict):
                return jsonable(value)
            result = {}
            for name, child in value.items():
                physical = f"{physical_prefix}.{name}" if physical_prefix else name
                logical = mapping.get(physical, physical).rsplit(".", 1)[-1]
                result[logical] = logical_values(child, physical)
            return result

        rows: list[dict[str, Any]] = []
        cursor = scanned = output_bytes = 0
        limit_hit = output_limit_hit = False
        for g in range(pf.metadata.num_row_groups):
            group_rows = pf.metadata.row_group(g).num_rows
            group_end = cursor + group_rows
            if not positions or positions[0] >= group_end:
                cursor = group_end
                continue
            for batch in pf.iter_batches(batch_size=1024, row_groups=[g]):
                end = cursor + batch.num_rows
                scanned += batch.num_rows
                if scanned > MAX_SCAN_ROWS:
                    limit_hit = True
                    break
                while positions and positions[0] < end:
                    pos = positions.pop(0)
                    value = batch.slice(pos - cursor, 1).to_pylist()[0]
                    row = {"position": pos, "values": logical_values(value)}
                    row_bytes = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
                    if output_bytes + row_bytes > 1024 * 1024:
                        output_limit_hit = True
                        break
                    rows.append(row)
                    output_bytes += row_bytes
                cursor = end
                if output_limit_hit or not positions:
                    break
            if limit_hit or output_limit_hit or not positions:
                break
            cursor = group_end
        if positions and not limit_hit and not output_limit_hit:
            raise MalformedFile("Some deletion vector positions could not be read from the Parquet file")
        return {"version": str(v), "data_file": f.path, "rows": rows, "total_deleted": decoded.cardinality,
                "row_limit": row_limit, "truncated": decoded.cardinality > len(rows), "scan_limit_reached": limit_hit,
                "output_limit_reached": output_limit_hit,
                "partition": {mapping.get(key, key): value for key, value in f.partition.items()}}
    finally:
        fh.close()


# ----------------------------------------------------------------------------- data rows
def _to_logical(value: Any, mapping: dict[str, str], physical_prefix: str = "") -> Any:
    """JSON-safe value with nested struct field names translated from physical to logical (column mapping)."""
    from otflens.readers.parquet import jsonable

    if not isinstance(value, dict):
        return jsonable(value)
    result = {}
    for name, child in value.items():
        physical = f"{physical_prefix}.{name}" if physical_prefix else name
        result[mapping.get(physical, physical).rsplit(".", 1)[-1]] = _to_logical(child, mapping, physical)
    return result


def _deleted_in(ranges: list[tuple[int, int]], start: int, end: int) -> int:
    """Deleted positions within [start, end)."""
    return sum(max(0, min(b + 1, end) - max(a, start)) for a, b in ranges)


def data_rows(handle: DeltaTableHandle, storage: AuthorizedStorage, path: str, version: str | None = None, *, offset: int = 0, limit: int = 50,
              columns: list[str] | None = None, filters: dict[str, Any] | None = None, include_deleted: bool = False) -> dict[str, Any]:
    """Rows of one data file as the table sees them: logical column names, partition values (which Delta does not store in the
    file) and, unless ``include_deleted``, without rows removed by the file's deletion vector. Bounded like the Parquet preview."""
    import pyarrow as pa
    import pyarrow.compute as pc

    from otflens.config import get_settings
    from otflens.errors import MalformedFile
    from otflens.readers.delta_dv import read_deletion_vector
    from otflens.readers.parquet import MAX_SCAN_ROWS, ParquetReader

    if offset < 0:
        raise ValidationFailed("offset must be >= 0")
    limit = max(1, min(limit, get_settings().max_row_preview))
    v = handle.resolve_version(version)
    live = handle.state_at(v)[0]
    f = live.get(path) or next((item for item in live.values() if item.uri == path), None)
    state = "live"
    if f is None:
        f, is_live = _find_file(handle, path)
        if f is None:
            raise NotFound("No add or remove action in the loaded log references this data file")
        state = "live" if is_live else "removed"
    logical_to_physical = handle.physical_columns(v)
    to_logical = {p: lg for lg, p in logical_to_physical.items()}
    top_level = [name for name in logical_to_physical if "." not in name]
    types: dict[str, str] = {}
    try:
        for field in getattr(handle.schema_at(v), "fields", None) or []:
            t = getattr(field, "type", None)
            types[str(getattr(field, "name", ""))] = t if isinstance(t, str) else str(getattr(t, "type", None) or (t.get("type") if isinstance(t, dict) else "complex"))
    except Exception:  # noqa: BLE001 - types are informational only
        types = {}
    partition = handle.logical_partition(f)

    ranges: list[tuple[int, int]] = []
    if f.dv is not None:
        decoded = read_deletion_vector(f.dv, handle.location, storage, max_ranges=10_000_000)
        if not decoded.healthy:
            raise MalformedFile("Deletion vector failed integrity checks; deleted rows cannot be reliably identified")
        ranges = decoded.ranges

    pf, fh = ParquetReader()._open(storage, f.uri)
    try:
        in_file = set(pf.schema_arrow.names)
        schema_cols = top_level or [to_logical.get(n, n) for n in pf.schema_arrow.names]
        for name in pf.schema_arrow.names:  # columns in the file that the current schema no longer has
            if to_logical.get(name, name) not in schema_cols:
                schema_cols.append(to_logical.get(name, name))

        def source(col: str) -> str:
            if logical_to_physical.get(col, col) in in_file:
                return "file"
            return "partition" if col in partition else "missing"

        wanted = columns or schema_cols
        unknown = [c for c in [*wanted, *(filters or {})] if c not in schema_cols]
        if unknown:
            raise ValidationFailed(f"Unknown column(s): {', '.join(dict.fromkeys(unknown))}", hint=f"Available: {', '.join(schema_cols)}")
        filters = filters or {}
        file_filters = {c: val for c, val in filters.items() if source(c) == "file"}
        other_filters = {c: val for c, val in filters.items() if source(c) != "file"}
        constant_mismatch = any((None if val is None else str(val)) != (partition.get(c) if source(c) == "partition" else None)
                                for c, val in other_filters.items())
        read_cols = list(dict.fromkeys(logical_to_physical.get(c, c) for c in [*wanted, *file_filters] if source(c) == "file"))

        rows: list[dict[str, Any]] = []
        positions: list[int] = []
        deleted_flags: list[bool] = []
        seen = scanned = 0
        truncated = False
        md = pf.metadata
        cursor = 0
        for g in range(md.num_row_groups if not constant_mismatch else 0):
            group_rows = md.row_group(g).num_rows
            group_end = cursor + group_rows
            if not file_filters:
                visible = group_rows if include_deleted else group_rows - _deleted_in(ranges, cursor, group_end)
                if seen + visible <= offset:
                    seen += visible
                    cursor = group_end
                    continue
            if scanned >= MAX_SCAN_ROWS:
                truncated = True
                break
            for batch in pf.iter_batches(batch_size=1024, row_groups=[g], columns=read_cols or [pf.schema_arrow.names[0]]):
                n = batch.num_rows
                scanned += n
                deleted = [False] * n
                for a, b in ranges:
                    if b < cursor or a >= cursor + n:
                        continue
                    for p in range(max(a, cursor), min(b + 1, cursor + n)):
                        deleted[p - cursor] = True
                keep = pa.array([True] * n) if include_deleted else pa.array([not d for d in deleted])
                tbl = pa.Table.from_batches([batch])
                for c, val in file_filters.items():
                    arr = tbl.column(logical_to_physical.get(c, c))
                    try:
                        target = pa.scalar(val, type=arr.type) if val is not None else None
                    except (pa.ArrowInvalid, pa.ArrowTypeError, ValueError):
                        target, arr = pa.scalar(str(val)), pc.cast(arr, pa.string(), safe=False)
                    keep = pc.and_(keep, pc.is_null(arr) if target is None else pc.fill_null(pc.equal(arr, target), False))
                idx = [i for i, k in enumerate(keep.to_pylist()) if k]
                for i in idx:
                    if seen >= offset and len(rows) < limit:
                        raw = tbl.slice(i, 1).to_pylist()[0]
                        row = {}
                        for c in wanted:
                            src = source(c)
                            if src == "file":
                                phys = logical_to_physical.get(c, c)
                                row[c] = _to_logical(raw.get(phys), to_logical, phys)
                            else:
                                row[c] = partition.get(c) if src == "partition" else None
                        rows.append(row)
                        positions.append(cursor + i)
                        deleted_flags.append(deleted[i])
                    seen += 1
                cursor += n
                if len(rows) >= limit:
                    break
            cursor = group_end
            if len(rows) >= limit:
                break
        total = None
        if not filters:
            total = md.num_rows if include_deleted else md.num_rows - _deleted_in(ranges, 0, md.num_rows)
        out: dict[str, Any] = {
            "version": str(v), "data_file": f.path, "file_state": state, "uri": f.uri,
            "columns": [{"name": c, "type": types.get(c), "source": source(c)} for c in wanted],
            "rows": rows, "row_positions": positions, "offset": offset, "limit": limit, "returned": len(rows),
            "total_rows": total, "rows_in_file": md.num_rows, "deleted_rows": _deleted_in(ranges, 0, md.num_rows),
            "include_deleted": include_deleted, "rows_scanned": scanned, "scan_truncated": truncated,
        }
        if include_deleted:
            out["deleted"] = deleted_flags
        return out
    finally:
        fh.close()


# ----------------------------------------------------------------------------- comparison
def _totals(files_: dict[str, DeltaFile]) -> dict[str, Any]:
    known = [f.logical_records for f in files_.values() if f.logical_records is not None]
    return {"files": len(files_), "bytes": sum(f.size or 0 for f in files_.values()), "records": sum(known) if len(known) == len(files_) else None,
            "deletion_vector_files": sum(1 for f in files_.values() if f.dv), "deleted_rows": sum(f.dv.cardinality for f in files_.values() if f.dv)}


def compare(handle: DeltaTableHandle, from_version: str | int, to_version: str | int, limit: int = 200) -> dict[str, Any]:
    a, b = handle.resolve_version(from_version), handle.resolve_version(to_version)
    fa, fb = handle.state_at(a)[0], handle.state_at(b)[0]
    added = [f for p, f in fb.items() if p not in fa]
    removed = [f for p, f in fa.items() if p not in fb]
    dv_changed = []
    for p, new in fb.items():
        old = fa.get(p)
        if old is not None and (old.dv.to_dict() if old.dv else None) != (new.dv.to_dict() if new.dv else None):
            dv_changed.append({"path": p, "deleted_rows_before": old.dv.cardinality if old.dv else 0, "deleted_rows_after": new.dv.cardinality if new.dv else 0,
                               "num_records": new.num_records})
    ta, tb = _totals(fa), _totals(fb)
    lo, hi = sorted((a, b))
    ops: dict[str, int] = defaultdict(int)
    for v in handle.versions:
        if lo < int(v.version_id) <= hi:
            ops[v.operation or "unknown"] += 1
    by_id = handle.column_mapping_mode() != "none"
    sa, sb = handle.schema_at(a), handle.schema_at(b)
    cfg_a, cfg_b = handle.config_at(a), handle.config_at(b)
    pa_, pb_ = handle.protocol_at(a), handle.protocol_at(b)
    delta = {k: (tb[k] - ta[k]) if tb[k] is not None and ta[k] is not None else None for k in ("files", "bytes", "records", "deletion_vector_files", "deleted_rows")}
    return {
        "from_version": str(a), "to_version": str(b), "direction": "forward" if a <= b else "backward",
        "totals": {"from": ta, "to": tb, "delta": delta},
        "added_files": [f.to_dict() for f in added[:limit]], "removed_files": [f.to_dict() for f in removed[:limit]],
        "added_total": len(added), "removed_total": len(removed), "deletion_vector_changes": dv_changed[:limit], "deletion_vector_changes_total": len(dv_changed),
        "truncated": max(len(added), len(removed), len(dv_changed)) > limit,
        "schema_changes": [c.model_dump(mode="json") for c in diff_schemas(sa, sb, by_id=by_id)] if sa is not sb else [],
        "partition_columns": {"from": handle.partition_columns_at(a), "to": handle.partition_columns_at(b), "changed": handle.partition_columns_at(a) != handle.partition_columns_at(b)},
        "configuration_changes": {k: {"old": cfg_a.get(k), "new": cfg_b.get(k)} for k in sorted(set(cfg_a) | set(cfg_b)) if cfg_a.get(k) != cfg_b.get(k)},
        "protocol_changed": pa_ != pb_, "protocol": {"from": pa_, "to": pb_}, "operations_between": dict(ops), "versions_between": max(hi - lo, 0),
    }


# ----------------------------------------------------------------------------- analytics
def _size_histogram(sizes: list[int]) -> list[dict[str, Any]]:
    out = []
    for lo, hi, label in SIZE_BUCKETS:
        in_bucket = [s for s in sizes if s >= lo and (hi is None or s < hi)]
        out.append({"label": label, "min_bytes": lo, "max_bytes": hi, "files": len(in_bucket), "bytes": sum(in_bucket)})
    return out


def analytics(handle: DeltaTableHandle, version: str | int | None = None, top_partitions: int = 25) -> dict[str, Any]:
    v = handle.resolve_version(version)
    live = list(handle.state_at(v)[0].values())
    sizes = sorted(f.size or 0 for f in live)
    parts: dict[str, dict[str, Any]] = {}
    for f in live:
        p = parts.setdefault(partition_key(handle, f) or "(unpartitioned)", {"partition": partition_key(handle, f) or "(unpartitioned)", "files": 0, "bytes": 0, "records": 0})
        p["files"] += 1
        p["bytes"] += f.size or 0
        p["records"] += f.logical_records or 0
    by_files = sorted(parts.values(), key=lambda p: -p["files"])
    counts = [p["files"] for p in parts.values()]
    median_files = statistics.median(counts) if counts else 0
    per_day: dict[str, int] = defaultdict(int)
    ops: dict[str, int] = defaultdict(int)
    for ver in handle.versions:
        if ver.timestamp_ms:
            per_day[time.strftime("%Y-%m-%d", time.gmtime(ver.timestamp_ms / 1000))] += 1
        ops[ver.operation or "unknown"] += 1

    def pct(p: float) -> int | None:
        return sizes[min(int(len(sizes) * p), len(sizes) - 1)] if sizes else None

    return {
        "version": str(v),
        "files": {"count": len(live), "bytes": sum(sizes), "min": sizes[0] if sizes else None, "max": sizes[-1] if sizes else None, "mean": int(statistics.mean(sizes)) if sizes else None,
                  "median": int(statistics.median(sizes)) if sizes else None, "p10": pct(0.10), "p90": pct(0.90), "histogram": _size_histogram(sizes),
                  "target_file_bytes": target_file_bytes(handle)},
        "partitions": {"count": len(parts), "top_by_files": by_files[:top_partitions], "max_files": by_files[0]["files"] if by_files else 0, "median_files": median_files,
                       "skew_ratio": (by_files[0]["files"] / median_files) if by_files and median_files else None},
        "deletion_vectors": {"files": sum(1 for f in live if f.dv), "deleted_rows": sum(f.dv.cardinality for f in live if f.dv),
                             "high_ratio_files": sum(1 for f in live if (f.deleted_ratio or 0) >= 0.3)},
        "growth": [{"version": int(x.version_id), "timestamp_ms": x.timestamp_ms, "files": x.total_data_files, "bytes": x.total_bytes, "records": x.total_records} for x in handle.versions],
        "commits": {"per_day": [{"day": d, "commits": n} for d, n in sorted(per_day.items())], "operations": [{"operation": o, "commits": n} for o, n in sorted(ops.items(), key=lambda kv: -kv[1])]},
    }


# ----------------------------------------------------------------------------- transaction log files
MAX_LOG_OBJECTS = 200_000
MAX_JSON_LOG_BYTES = 5 * 1024 * 1024
MAX_PARQUET_LOG_BYTES = 128 * 1024 * 1024
_LOG_KIND_LABEL = {"commit": "JSON commit", "checkpoint": "checkpoint", "checkpoint_v2": "v2 checkpoint", "compacted": "compacted log", "crc": "checksum (.crc)",
                   "last_checkpoint": "_last_checkpoint", "sidecar": "sidecar", "staged_commit": "staged commit", "other": "other"}
_MAP_KEYS = ("partitionValues", "configuration", "tags")


def _jsonable(value: Any, key: str | None = None) -> Any:
    import base64
    import datetime as dt
    from decimal import Decimal

    if isinstance(value, bytes):
        return "base64:" + base64.b64encode(value[:64]).decode() + ("…" if len(value) > 64 else "")
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        if key in _MAP_KEYS and all(isinstance(x, tuple) and len(x) == 2 for x in value):
            return {str(k): _jsonable(v) for k, v in value}  # Arrow returns map columns as lists of pairs
        return [_jsonable(v) for v in value]
    return value if isinstance(value, str | int | float | bool) or value is None else str(value)


def _drop_nulls(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _drop_nulls(v) for k, v in value.items() if v is not None}
    return value


def log_files(handle: DeltaTableHandle, storage: AuthorizedStorage) -> dict[str, Any]:
    """Every object under ``_delta_log`` with its kind, version, size and whether OTF Lens used it to rebuild the table."""
    from otflens.formats.delta import classify_log_file

    log = join_uri(handle.location, "_delta_log")
    prefix = log.rstrip("/") + "/"
    times = {int(v.version_id): v.timestamp_ms for v in handle.versions}
    items: list[dict[str, Any]] = []
    truncated = False
    for i, obj in enumerate(storage.list(log, recursive=True, limit=MAX_LOG_OBJECTS + 1)):
        if i >= MAX_LOG_OBJECTS:
            truncated = True
            break
        if obj.is_dir:
            continue
        p = obj.path.replace("\\", "/")
        rel = p[len(prefix):] if p.lower().startswith(prefix.lower()) else p.split("_delta_log/", 1)[-1]
        c = classify_log_file(rel)
        v = c["version"]
        if c["kind"] == "commit":
            if v in handle.commits and v != handle.checkpoint_version:
                state, note = "replayed", f"{len(handle.commits[v])} actions read"
            elif handle.checkpoint_version is not None and v is not None and v <= handle.checkpoint_version:
                state, note = "not read", "covered by the checkpoint used to rebuild the table"
            else:
                state, note = "not read", "not loaded"
        elif c["kind"] == "checkpoint":
            if v == handle.checkpoint_version:
                state, note = "baseline", "table state was rebuilt from this checkpoint"
            elif handle.history_complete:
                state, note = "available", "not needed: the full commit history was replayed"
            else:
                state, note = "older", "an earlier checkpoint than the one used"
        elif c["kind"] in ("checkpoint_v2", "sidecar"):
            state, note = "unsupported", "v2 checkpoints are not read"
        else:
            state, note = "informational", ""
        items.append({"name": rel, "path": obj.path, "kind": c["kind"], "label": _LOG_KIND_LABEL.get(c["kind"], c["kind"]), "version": v, "end_version": c["end_version"],
                      "part": c["part"], "parts": c["parts"], "format": c["format"], "size_bytes": obj.size, "mtime_ms": obj.mtime_ms, "state": state, "note": note,
                      "actions": len(handle.commits[v]) if c["kind"] == "commit" and state == "replayed" and v is not None else None,
                      "commit_time_ms": times.get(v) if c["kind"] == "commit" and v is not None else None})
    items.sort(key=lambda x: (-(x["version"] if x["version"] is not None else -1), x["kind"], x["name"]))
    commits = [x for x in items if x["kind"] == "commit"]
    cps = sorted({x["version"] for x in items if x["kind"] == "checkpoint"})
    versions = sorted(x["version"] for x in commits)
    gaps = [n for n in range(versions[0], versions[-1] + 1) if n not in set(versions)] if versions else []
    last = next((x for x in items if x["kind"] == "last_checkpoint"), None)
    return {
        "items": items, "truncated": truncated, "log_location": log,
        "summary": {"files": len(items), "bytes": sum(x["size_bytes"] or 0 for x in items), "commits": len(commits), "checkpoint_versions": cps, "latest_checkpoint": cps[-1] if cps else None,
                    "first_commit_file": versions[0] if versions else None, "latest_commit_file": versions[-1] if versions else None, "missing_commit_files": gaps[:50],
                    "crc_files": sum(1 for x in items if x["kind"] == "crc"), "compacted_files": sum(1 for x in items if x["kind"] == "compacted"),
                    "has_last_checkpoint": last is not None, "loaded_from_checkpoint": handle.checkpoint_version, "history_complete": handle.history_complete},
    }


def log_file_content(handle: DeltaTableHandle, storage: AuthorizedStorage, name: str, limit: int = 200) -> dict[str, Any]:
    """Contents of one log object: actions of a commit, JSON of small files, or schema, counts and the first rows of a checkpoint."""
    import json

    import pyarrow as pa
    import pyarrow.parquet as pq

    from otflens.errors import MalformedFile
    from otflens.formats.delta import classify_log_file

    if not name or name.startswith("/") or "\\" in name or any(seg in ("", "..", ".") for seg in name.split("/")):
        raise ValidationFailed("Invalid log file name", hint="Use the name exactly as listed, relative to _delta_log.")
    path = join_uri(handle.location, "_delta_log", name)
    c = classify_log_file(name)
    info = storage.stat(path)
    if info is None:
        raise NotFound(f"No such log file: {name}")
    base = {"name": name, "path": path, "kind": c["kind"], "label": _LOG_KIND_LABEL.get(c["kind"], c["kind"]), "version": c["version"], "size_bytes": info.size, "mtime_ms": info.mtime_ms}
    if c["format"] == "json":
        text = storage.read_all(path, max_bytes=MAX_JSON_LOG_BYTES).decode("utf-8", errors="replace")
        lines = [ln for ln in text.splitlines() if ln.strip()]
        try:
            parsed = [json.loads(ln) for ln in lines]
        except json.JSONDecodeError as exc:
            raise MalformedFile(f"{name} is not valid JSON", hint="A truncated or corrupt log file prevents the table from being read.") from exc
        if c["kind"] in ("commit", "compacted", "staged_commit"):
            counts: dict[str, int] = {}
            for a in parsed:
                for k in a if isinstance(a, dict) else ():
                    counts[k] = counts.get(k, 0) + 1
            return {**base, "content_type": "actions", "action_counts": counts, "total": len(parsed), "truncated": len(parsed) > limit,
                    "actions": [_trim(a) for a in parsed[:limit]]}
        return {**base, "content_type": "json", "content": parsed[0] if len(parsed) == 1 else parsed}
    if c["format"] == "parquet":
        data = storage.read_all(path, max_bytes=MAX_PARQUET_LOG_BYTES)
        try:
            pf = pq.ParquetFile(pa.BufferReader(data))
        except pa.ArrowException as exc:
            raise MalformedFile(f"{name} is not a readable Parquet file") from exc
        names = pf.schema_arrow.names
        counts = {}
        for kind in ("protocol", "metaData", "add", "remove", "txn", "domainMetadata", "sidecar", "checkpointMetadata"):
            if kind in names:
                col = pf.read(columns=[kind]).column(0)
                counts[kind] = len(col) - col.null_count
        rows: list[Any] = []
        for batch in pf.iter_batches(batch_size=limit):
            rows.extend(_drop_nulls(_jsonable(r)) for r in batch.to_pylist())
            if len(rows) >= limit:
                break
        rows = rows[:limit]
        return {**base, "content_type": "checkpoint", "rows_total": pf.metadata.num_rows, "row_groups": pf.metadata.num_row_groups, "action_counts": counts,
                "columns": [{"name": f.name, "type": str(f.type)[:120]} for f in pf.schema_arrow], "rows": [_trim(r) for r in rows], "truncated": pf.metadata.num_rows > limit,
                "is_baseline": c["version"] == handle.checkpoint_version}
    return {**base, "content_type": "unsupported", "note": "This file type is not displayed."}


def _trim(action: Any) -> Any:
    if isinstance(action, dict):
        return {k: ({**v, "stats": v["stats"][:400] + "... (truncated)"} if isinstance(v, dict) and isinstance(v.get("stats"), str) and len(v["stats"]) > 400 else v) for k, v in action.items()}
    return action


# ----------------------------------------------------------------------------- storage comparison
def object_key(uri: str) -> str:
    n = normalize_uri(uri)
    return n.lower() if os.name == "nt" and n.startswith("file://") else n


def is_hidden_path(rel: str) -> bool:
    return any(seg.startswith(HIDDEN_PREFIXES) for seg in rel.split("/"))


@dataclass
class ObjectListing:
    objects: dict[str, Any]  # object_key -> ObjectInfo, excluding the log and hidden paths
    truncated: bool = False
    error: str | None = None
    listed_at_ms: int = 0


def list_table_objects(handle: DeltaTableHandle, storage: AuthorizedStorage, *, max_objects: int = 1_000_000) -> ObjectListing:
    root = handle.location.rstrip("/")
    root_key = object_key(root)
    objects: dict[str, Any] = {}
    truncated = False
    try:
        for i, obj in enumerate(storage.list(root, recursive=True, limit=max_objects + 1)):
            if i >= max_objects:
                truncated = True
                break
            k = object_key(obj.path)
            rel = k[len(root_key):].lstrip("/") if k.startswith(root_key) else k
            if not obj.is_dir and not is_hidden_path(rel):
                objects[k] = obj
    except Exception as exc:  # noqa: BLE001 - reported to the caller, never hidden
        return ObjectListing({}, error=getattr(exc, "message", f"{type(exc).__name__}: {str(exc)[:200]}"), listed_at_ms=int(time.time() * 1000))
    return ObjectListing(objects, truncated=truncated, listed_at_ms=int(time.time() * 1000))


def storage_comparison(handle: DeltaTableHandle, storage: AuthorizedStorage, *, max_objects: int = 1_000_000, grace_hours: float = 72.0,
                       listing: ObjectListing | None = None) -> dict[str, Any]:
    """Compare the object listing with what the log references. Statements about missing/unreferenced files are only made for a complete listing."""
    root = handle.location.rstrip("/")
    live, tombstones = handle.live, handle.tombstones
    live_keys = {object_key(f.uri): f for f in live.values() if not f.external}
    tomb_keys = {object_key(f.uri): f for f in tombstones.values() if not f.external}
    dv_keys: dict[str, DeltaFile] = {}
    for f in live.values():
        if f.dv is not None and f.dv.storage_type == "u":
            try:
                p = f.dv.resolve_path(handle.location)
                if p:
                    dv_keys[object_key(p)] = f
            except Exception:  # noqa: BLE001 - malformed descriptors are reported by the integrity diagnostic
                continue
    found = listing or list_table_objects(handle, storage, max_objects=max_objects)
    if found.error is not None:
        return {"listed": False, "listing_error": found.error}
    listed, truncated = found.objects, found.truncated
    now = int(time.time() * 1000)
    grace_cutoff = now - int(grace_hours * HOUR_MS)
    referenced = set(live_keys) | set(tomb_keys) | set(dv_keys)
    missing = [live_keys[k] for k in live_keys if k not in listed] if not truncated else []
    missing_dv = [dv_keys[k] for k in dv_keys if k not in listed] if not truncated else []
    orphans, recent = [], 0
    for k, obj in listed.items():
        if k in referenced:
            continue
        if obj.mtime_ms and obj.mtime_ms > grace_cutoff:
            recent += 1
            continue
        orphans.append(obj)
    removed_present = [(tomb_keys[k], listed[k]) for k in tomb_keys if k in listed]
    return {
        "listed": True, "truncated": truncated, "objects_listed": len(listed), "live_files": len(live_keys), "live_files_found": sum(1 for k in live_keys if k in listed),
        "missing_files": [{"path": f.path, "size_bytes": f.size} for f in missing[:200]], "missing_total": len(missing),
        "missing_deletion_vectors": [{"path": f.path, "location": f.dv.resolve_path(handle.location) if f.dv else None} for f in missing_dv[:200]], "missing_dv_total": len(missing_dv),
        "unreferenced": [{"path": o.path, "size_bytes": o.size, "mtime_ms": o.mtime_ms} for o in sorted(orphans, key=lambda o: -o.size)[:200]],
        "unreferenced_total": len(orphans), "unreferenced_bytes": sum(o.size for o in orphans), "recent_unreferenced_skipped": recent, "grace_hours": grace_hours,
        "removed_still_present": [{"path": t.path, "size_bytes": o.size, "deletion_timestamp_ms": t.deletion_timestamp} for t, o in removed_present[:200]],
        "removed_still_present_total": len(removed_present), "removed_still_present_bytes": sum(o.size for _, o in removed_present),
        "listed_at_ms": now, "table_prefix": join_uri(root, ""),
    }
