"""Exports: CSV inventories, metadata ZIP, golden fixtures. Large outputs stream or go to temp files."""

from __future__ import annotations

import csv
import io
import json
import tempfile
import zipfile
from collections.abc import Iterator
from typing import Any

from otflens.formats.iceberg.index import FileFilter, row_to_fileref
from otflens.formats.iceberg.plugin import IcebergTableHandle, decode_avro
from otflens.secure import redact

FILE_CSV_COLUMNS = ["path", "file_type", "status", "file_format", "size_bytes", "record_count", "partition", "partition_spec_id", "added_in_snapshot",
                    "sequence_number", "manifest", "referenced_data_file"]


def files_csv(handle: IcebergTableHandle, snapshot_id: str | None, flt: FileFilter | None = None) -> Iterator[str]:
    snap = handle.resolve_snapshot(snapshot_id)
    idx = handle.ensure_index()
    flt = flt or FileFilter()
    where, args = flt.to_sql()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(FILE_CSV_COLUMNS)
    yield buf.getvalue()
    if snap is None:
        return
    with idx.conn() as c:
        cur = c.execute(
            f"SELECT e.* FROM entries e JOIN manifest_snapshots ms ON ms.manifest = e.manifest AND ms.snapshot_id = ? WHERE {where} ORDER BY e.id",
            [snap.snapshot_id, *args])
        while True:
            rows = cur.fetchmany(2000)
            if not rows:
                break
            buf = io.StringIO()
            w = csv.writer(buf)
            for r in rows:
                f = row_to_fileref(r)
                w.writerow([_csv_safe(x) for x in [f.path, f.file_type.value, f.status.value if f.status else "", f.file_format, f.size_bytes, f.record_count,
                                                   json.dumps(f.partition, default=str), f.partition_spec_id, f.snapshot_id, f.sequence_number,
                                                   f.manifest_path, f.referenced_data_file]])
            yield buf.getvalue()


def _csv_safe(v: Any) -> Any:
    """Neutralise spreadsheet formula injection in exported text."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def snapshots_csv(handle: IcebergTableHandle) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    cols = ["snapshot_id", "parent_id", "timestamp_ms", "operation", "schema_id", "manifest_list", "sequence_number", "added_files", "removed_files",
            "added_records", "deleted_records", "total_records", "total_bytes", "total_data_files", "total_delete_files"]
    w.writerow(cols)
    for v in handle.list_versions():
        w.writerow([_csv_safe(getattr(v, "version_id" if c == "snapshot_id" else c)) for c in cols])
    return buf.getvalue()


def metadata_zip(handle: IcebergTableHandle, *, diagnostics: dict[str, Any] | None = None, connection: dict[str, Any] | None = None,
                 max_manifests: int = 200, max_records: int = 5000) -> str:
    """Write a ZIP to a temp file and return its path: metadata.json, decoded manifest lists/manifests, inventories, diagnostics."""
    tmp = tempfile.NamedTemporaryFile(prefix="otflens-export-", suffix=".zip", delete=False)  # noqa: SIM115
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("metadata.json", json.dumps(handle.md.raw, indent=2))
        z.writestr("snapshots.csv", snapshots_csv(handle))
        manifest_count = 0
        errors: list[str] = []
        for s in handle.md.snapshots:
            if s.manifest_list:
                try:
                    z.writestr(f"manifest-lists/{s.snapshot_id}.json", json.dumps(decode_avro(handle.storage, s.manifest_list, limit=max_records), indent=2, default=str))
                except Exception as exc:  # noqa: BLE001 - listed in errors.txt instead of failing the export
                    errors.append(f"manifest list {s.manifest_list}: {getattr(exc, 'message', exc)}")
        seen: set[str] = set()
        for s in handle.md.snapshots:
            try:
                ms = handle.manifests(s.snapshot_id)
            except Exception:  # noqa: BLE001
                continue
            for m in ms:
                if m.path in seen or manifest_count >= max_manifests:
                    continue
                seen.add(m.path)
                try:
                    z.writestr(f"manifests/{m.path.rsplit('/', 1)[-1]}.json", json.dumps(decode_avro(handle.storage, m.path, limit=max_records), indent=2, default=str))
                    manifest_count += 1
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"manifest {m.path}: {getattr(exc, 'message', exc)}")
        buf = io.StringIO()
        for chunk in files_csv(handle, None):
            buf.write(chunk)
        z.writestr("files-current-snapshot.csv", buf.getvalue())
        if diagnostics:
            z.writestr("diagnostics.json", json.dumps(diagnostics, indent=2, default=str))
        if connection:
            z.writestr("connection.sanitized.json", json.dumps(redact(connection), indent=2, default=str))
        z.writestr("README.txt", "OTF Lens metadata export\n"
                   f"table location: {handle.md.location}\nmetadata file: {handle.md.metadata_location}\n"
                   "Secrets are never included. Manifests are decoded Avro (bytes shown as hex).\n")
        if errors:
            z.writestr("errors.txt", "\n".join(errors))
    tmp.close()
    return tmp.name


# ----------------------------------------------------------------------------- golden metadata
def build_golden(handle: IcebergTableHandle, *, diagnostics: dict[str, Any] | None = None) -> dict[str, Any]:
    """Sanitised, stable representation for regression testing: no uuids, locations, timestamps or snapshot ids."""
    md = handle.md
    order = {s.snapshot_id: i for i, s in enumerate(sorted(md.snapshots, key=lambda s: (s.timestamp_ms, s.snapshot_id)))}
    golden: dict[str, Any] = {
        "golden_version": 1, "format": "iceberg", "format_version": md.format_version,
        "schemas": [{"schema_id": s.schema_id, "fields": [{"id": fid, "name": path, "type": f.type, "required": f.required}
                                                           for fid, (path, f) in sorted(s.flat().items())]} for s in md.schemas],
        "current_schema_id": md.current_schema_id,
        "partition_specs": [{"spec_id": s.spec_id, "fields": [{"name": f.name, "transform": f.transform, "source_id": f.source_id} for f in s.fields]} for s in md.specs],
        "default_spec_id": md.default_spec_id,
        "sort_orders": [{"order_id": o.order_id, "fields": [f.model_dump() for f in o.fields]} for o in md.sort_orders],
        "properties": {k: v for k, v in sorted(md.properties.items()) if not any(t in k.lower() for t in ("secret", "token", "password", "key"))},
        "snapshots": [{"ordinal": order[s.snapshot_id], "operation": s.summary.get("operation"), "parent_ordinal": order.get(s.parent_snapshot_id or -1),
                       "schema_id": s.schema_id, "has_manifest_list": bool(s.manifest_list)} for s in sorted(md.snapshots, key=lambda s: order[s.snapshot_id])],
        "refs": {n: {"type": r.get("type"), "ordinal": order.get(r.get("snapshot-id") or -1)} for n, r in sorted(md.refs.items())},
        "counts": {"snapshots": len(md.snapshots), "schemas": len(md.schemas), "specs": len(md.specs), "metadata_log": len(md.metadata_log)},
    }
    cur = md.current_snapshot_id
    if cur is not None:
        from otflens.services.analysis import snapshot_aggregates

        a = snapshot_aggregates(handle, cur)
        golden["layout"] = {
            "data_files": a["data"]["files"], "data_bytes": a["data"]["bytes"], "records": a["data"]["records"],
            "delete_files": {k: v["files"] for k, v in sorted(a["deletes"].items())},
            "manifests": {str(m["content"]): m["n"] for m in a["manifests"]}, "partitions": len(a["partitions"]),
            "size_histogram": [h["files"] for h in a["size_histogram"]],
        }
    if diagnostics:
        golden["findings"] = sorted({f["finding_id"] for f in diagnostics["findings"] if f["status"] == "fail"})
        golden["health_overall"] = diagnostics["health"]["overall"]
    return golden


def compare_golden(golden: dict[str, Any], current: dict[str, Any], *, tolerance: float = 0.0) -> dict[str, Any]:
    diffs: list[dict[str, Any]] = []

    def walk(a: Any, b: Any, path: str) -> None:
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b)):
                if k not in a:
                    diffs.append({"path": f"{path}.{k}" if path else k, "change": "added", "actual": b[k]})
                elif k not in b:
                    diffs.append({"path": f"{path}.{k}" if path else k, "change": "removed", "expected": a[k]})
                else:
                    walk(a[k], b[k], f"{path}.{k}" if path else k)
        elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for i, (x, y) in enumerate(zip(a, b, strict=True)):
                walk(x, y, f"{path}[{i}]")
        elif isinstance(a, int | float) and isinstance(b, int | float) and not isinstance(a, bool) and tolerance and a:
            if abs(a - b) / abs(a) > tolerance:
                diffs.append({"path": path, "change": "changed", "expected": a, "actual": b})
        elif a != b:
            diffs.append({"path": path, "change": "changed", "expected": a, "actual": b})

    walk(golden, current, "")
    return {"matches": not diffs, "differences": diffs, "tolerance": tolerance}
