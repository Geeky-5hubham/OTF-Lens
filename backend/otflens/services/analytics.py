"""Analytics datasets for charts. Every series is derived from snapshot summaries or manifest entries."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any

from otflens.formats.iceberg.index import FileFilter
from otflens.formats.iceberg.plugin import IcebergTableHandle
from otflens.services.analysis import DEFAULT_THRESHOLDS, SIZE_BUCKETS, target_file_bytes

ENGINE_KEYS = ("engine-name", "engine-version", "app-id", "spark.app.id", "trino_query_id", "flink.job-id", "iceberg-version", "added-by")


def _filter_sql(handle: IcebergTableHandle, snapshot_id: int | None, *, date_from_ms: int | None, date_to_ms: int | None, partition: str | None,
                file_format: str | None, content_type: str | None) -> tuple[str, list[Any]]:
    flt = FileFilter(partition_contains=partition, file_format=file_format, file_type=[content_type] if content_type else None)
    where, args = flt.to_sql()
    join = ""
    jargs: list[Any] = []
    if snapshot_id is not None:
        join = " JOIN manifest_snapshots ms ON ms.manifest = e.manifest AND ms.snapshot_id = ? "
        jargs = [snapshot_id]
    extra = ""
    eargs: list[Any] = []
    if date_from_ms is not None or date_to_ms is not None:
        # restrict to files whose adding snapshot falls in the range
        times = {s.snapshot_id: s.timestamp_ms for s in handle.md.snapshots}
        ids = [i for i, t in times.items() if (date_from_ms is None or t >= date_from_ms) and (date_to_ms is None or t <= date_to_ms)]
        extra = f" AND e.snapshot_id IN ({','.join('?' * len(ids)) or 'NULL'})"
        eargs = ids
    return f"FROM entries e {join} WHERE {where}{extra}", jargs + args + eargs


def file_analytics(handle: IcebergTableHandle, *, snapshot_id: str | None = None, date_from_ms: int | None = None, date_to_ms: int | None = None,
                   partition: str | None = None, file_format: str | None = None, content_type: str | None = None,
                   thresholds: dict[str, Any] | None = None) -> dict[str, Any]:
    th = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    snap = handle.resolve_snapshot(snapshot_id)
    idx = handle.ensure_index()
    sid = snap.snapshot_id if snap else None
    base, args = _filter_sql(handle, sid, date_from_ms=date_from_ms, date_to_ms=date_to_ms, partition=partition, file_format=file_format, content_type=content_type)
    target = target_file_bytes(handle, th)
    small = th["small_file_bytes"]
    over = target * th["oversized_factor"]
    hist = []
    for lo, hi, label in SIZE_BUCKETS:
        r = idx.rows(f"SELECT COUNT(*) n, COALESCE(SUM(e.size),0) b {base} AND e.size >= ? AND e.size < ?", [*args, lo, hi])[0]
        hist.append({"bucket": label, "min": lo, "max": hi, "files": r["n"], "bytes": r["b"]})
    cat = idx.rows(
        f"SELECT SUM(e.size < ?) small, SUM(e.size >= ? AND e.size <= ?) target, SUM(e.size > ?) oversized, COUNT(*) total {base}",
        [small, small, over, over, *args])[0]
    parts = idx.rows(
        f"SELECT e.partition_key k, e.partition_json pj, COUNT(*) files, COALESCE(SUM(e.size),0) bytes, COALESCE(SUM(e.records),0) records {base} "
        f"GROUP BY e.partition_key ORDER BY bytes DESC LIMIT 500", args)
    heat = []
    for p in parts:
        vals = json.loads(p["pj"]) if p["pj"] else {}
        heat.append({"partition": p["k"] or "(unpartitioned)", "values": vals, "files": p["files"], "bytes": p["bytes"], "records": p["records"]})
    return {
        "snapshot_id": str(sid) if sid is not None else None, "filters": {"date_from_ms": date_from_ms, "date_to_ms": date_to_ms, "partition": partition,
                                                                         "file_format": file_format, "content_type": content_type},
        "size_histogram": hist,
        "size_categories": {"small": cat["small"] or 0, "target": cat["target"] or 0, "oversized": cat["oversized"] or 0, "total": cat["total"] or 0,
                            "small_threshold_bytes": small, "oversized_threshold_bytes": over, "target_file_bytes": target},
        "partition_heatmap": heat, "files_per_partition": [{"partition": h["partition"], "files": h["files"]} for h in heat],
        "bytes_per_partition": [{"partition": h["partition"], "bytes": h["bytes"]} for h in heat],
    }


def growth(handle: IcebergTableHandle) -> dict[str, Any]:
    """Growth series straight from snapshot summaries (no estimation). Missing summary fields stay null."""
    series = []
    for v in handle.list_versions():
        series.append({
            "snapshot_id": v.version_id, "timestamp_ms": v.timestamp_ms, "operation": v.operation, "total_records": v.total_records,
            "total_bytes": v.total_bytes, "total_data_files": v.total_data_files, "total_delete_files": v.total_delete_files,
            "added_records": v.added_records, "added_files": v.added_files, "deleted_records": v.deleted_records,
        })
    return {"source": "snapshot summaries", "series": series}


def _bucket_ts(ts_ms: int, unit: str) -> str:
    dt = datetime.fromtimestamp(ts_ms / 1000, UTC)
    return dt.strftime("%Y-%m-%d %H:00") if unit == "hour" else dt.strftime("%Y-%m-%d")


def commit_activity(handle: IcebergTableHandle, *, unit: str = "day", date_from_ms: int | None = None, date_to_ms: int | None = None) -> dict[str, Any]:
    snaps = [s for s in handle.md.snapshots if (date_from_ms is None or s.timestamp_ms >= date_from_ms) and (date_to_ms is None or s.timestamp_ms <= date_to_ms)]
    timeline: Counter[str] = Counter()
    ops: Counter[str] = Counter()
    engines: dict[str, Counter[str]] = defaultdict(Counter)
    per_engine_commits: Counter[str] = Counter()
    for s in snaps:
        timeline[_bucket_ts(s.timestamp_ms, unit)] += 1
        ops[s.summary.get("operation", "unknown")] += 1
        eng = s.summary.get("engine-name") or s.summary.get("app-id") or s.summary.get("added-by") or "unknown"
        ver = s.summary.get("engine-version")
        label = f"{eng} {ver}" if ver and eng != "unknown" else eng
        per_engine_commits[label] += 1
        for k in ENGINE_KEYS:
            if k in s.summary:
                engines[k][s.summary[k]] += 1
    return {
        "unit": unit, "timeline": [{"bucket": k, "commits": v} for k, v in sorted(timeline.items())],
        "operations": [{"operation": k, "commits": v} for k, v in ops.most_common()],
        "writers": [{"writer": k, "commits": v} for k, v in per_engine_commits.most_common()],
        "writer_fields_seen": {k: dict(v.most_common(10)) for k, v in engines.items()},
        "snapshot_timeline": [{"snapshot_id": str(s.snapshot_id), "timestamp_ms": s.timestamp_ms, "operation": s.summary.get("operation"),
                               "added_records": s.summary_int("added-records"), "added_files": s.summary_int("added-data-files")}
                              for s in sorted(snaps, key=lambda s: s.timestamp_ms)],
        "total_commits": len(snaps),
    }
