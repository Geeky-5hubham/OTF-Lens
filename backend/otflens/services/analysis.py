"""Format-neutral aggregates computed from the file index (single SQL passes - no file lists in memory)."""

from __future__ import annotations

import json
import statistics
from typing import Any

DEFAULT_THRESHOLDS: dict[str, Any] = {
    "small_file_bytes": 32 * 1024 * 1024,
    "default_target_file_bytes": 512 * 1024 * 1024,
    "oversized_factor": 2.0,
    "small_file_ratio_warn": 0.30,
    "small_file_ratio_high": 0.60,
    "small_file_min_count": 10,
    "max_manifests_warn": 100,
    "manifest_small_avg_entries": 20,
    "partition_skew_ratio": 10.0,
    "partition_skew_min_partitions": 4,
    "delete_ratio_warn": 0.10,
    "delete_ratio_high": 0.30,
    "delete_files_per_data_file_warn": 0.5,
    "max_snapshots_warn": 200,
    "stale_snapshot_days": 30,
    "stats_missing_ratio_warn": 0.10,
    "tiny_commit_records": 100,
    "tiny_commit_burst": 10,
    "tiny_commit_window_minutes": 60,
    "unbalanced_cv": 1.5,
    "orphan_grace_hours": 72,
}

SIZE_BUCKETS = [
    (0, 1024 * 1024, "<1 MiB"), (1024 * 1024, 8 * 1024 * 1024, "1-8 MiB"), (8 * 1024 * 1024, 32 * 1024 * 1024, "8-32 MiB"),
    (32 * 1024 * 1024, 128 * 1024 * 1024, "32-128 MiB"), (128 * 1024 * 1024, 512 * 1024 * 1024, "128-512 MiB"),
    (512 * 1024 * 1024, 1024 * 1024 * 1024, "512 MiB-1 GiB"), (1024 * 1024 * 1024, 1 << 62, ">1 GiB"),
]


def target_file_bytes(handle, thresholds: dict[str, Any]) -> int:
    prop = handle.table().properties.get("write.target-file-size-bytes")
    try:
        return int(prop) if prop else int(thresholds["default_target_file_bytes"])
    except ValueError:
        return int(thresholds["default_target_file_bytes"])


def snapshot_aggregates(handle, snapshot_id: int | None, thresholds: dict[str, Any] | None = None) -> dict[str, Any]:
    """All the evidence the diagnostics/analytics need for one snapshot. Requires the file index."""
    th = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    idx = handle.ensure_index()
    if snapshot_id is None:
        return {"snapshot_id": None, "empty": True}
    j = " JOIN manifest_snapshots ms ON ms.manifest = e.manifest AND ms.snapshot_id = ? "
    base = f"FROM entries e {j} WHERE e.status != 2"
    sid = [snapshot_id]
    target = target_file_bytes(handle, th)
    small = int(th["small_file_bytes"])
    oversized = int(target * th["oversized_factor"])

    data = idx.rows(
        f"SELECT COUNT(*) files, COALESCE(SUM(e.size),0) bytes, COALESCE(SUM(e.records),0) records, COALESCE(MIN(e.size),0) min_size, "
        f"COALESCE(MAX(e.size),0) max_size, COALESCE(AVG(e.size),0) avg_size, "
        f"COALESCE(SUM(CASE WHEN e.size < ? THEN 1 ELSE 0 END),0) small_files, "
        f"COALESCE(SUM(CASE WHEN e.size < ? THEN e.size ELSE 0 END),0) small_bytes, "
        f"COALESCE(SUM(CASE WHEN e.size > ? THEN 1 ELSE 0 END),0) oversized_files, "
        f"COALESCE(SUM(CASE WHEN e.n_bounds = 0 THEN 1 ELSE 0 END),0) no_bounds, "
        f"COALESCE(SUM(CASE WHEN e.n_nulls = 0 THEN 1 ELSE 0 END),0) no_null_counts, "
        f"COALESCE(SUM(CASE WHEN e.n_cols = 0 THEN 1 ELSE 0 END),0) no_metrics "
        f"{base} AND e.file_type = 'data'", [small, small, oversized, *sid])[0]
    deletes = {r["file_type"]: r for r in idx.rows(
        f"SELECT e.file_type, COUNT(*) files, COALESCE(SUM(e.records),0) records, COALESCE(SUM(e.size),0) bytes {base} "
        f"AND e.file_type != 'data' GROUP BY e.file_type", sid)}
    manifests = idx.rows(
        "SELECT m.content, COUNT(*) n, COALESCE(SUM(m.added_files+m.existing_files+m.deleted_files),0) entries, "
        "COALESCE(SUM(m.length),0) bytes FROM manifests m JOIN manifest_snapshots ms ON ms.manifest = m.path "
        "WHERE ms.snapshot_id = ? GROUP BY m.content", sid)
    parts = idx.rows(
        f"SELECT e.partition_key k, COUNT(*) files, COALESCE(SUM(e.size),0) bytes, COALESCE(SUM(e.records),0) records, "
        f"COALESCE(AVG(e.size),0) avg_size {base} AND e.file_type = 'data' GROUP BY e.partition_key", sid)
    hist = []
    for lo, hi, label in SIZE_BUCKETS:
        r = idx.rows(f"SELECT COUNT(*) n, COALESCE(SUM(e.size),0) b {base} AND e.file_type = 'data' AND e.size >= ? AND e.size < ?", [*sid, lo, hi])[0]
        hist.append({"bucket": label, "min": lo, "max": hi, "files": r["n"], "bytes": r["b"]})
    spec_dist = idx.rows(f"SELECT e.spec_id, COUNT(*) files, COALESCE(SUM(e.size),0) bytes {base} AND e.file_type='data' GROUP BY e.spec_id", sid)
    fmt_dist = idx.rows(f"SELECT UPPER(e.format) fmt, COUNT(*) files, COALESCE(SUM(e.size),0) bytes {base} GROUP BY UPPER(e.format)", sid)
    return {
        "snapshot_id": snapshot_id, "target_file_bytes": target, "small_file_bytes": small, "oversized_file_bytes": oversized,
        "data": data, "deletes": deletes, "manifests": manifests, "partitions": parts, "size_histogram": hist,
        "spec_distribution": spec_dist, "format_distribution": fmt_dist, "thresholds": th,
    }


def partition_skew(parts: list[dict[str, Any]], min_partitions: int = 4) -> dict[str, Any] | None:
    if len(parts) < min_partitions:
        return None
    by_bytes = sorted(parts, key=lambda p: p["bytes"], reverse=True)
    sizes = [p["bytes"] for p in parts]
    median = statistics.median(sizes)
    top = by_bytes[0]
    if median <= 0:
        return None
    return {"max_partition": top["k"], "max_bytes": top["bytes"], "median_bytes": median, "ratio": top["bytes"] / median,
            "partition_count": len(parts), "top": [{"partition": p["k"], "bytes": p["bytes"], "files": p["files"]} for p in by_bytes[:5]]}


def coefficient_of_variation(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    mean = statistics.fmean(values)
    return statistics.pstdev(values) / mean if mean else None


def stats_json_for(row: dict[str, Any]) -> list[dict[str, Any]]:
    return json.loads(row["stats_json"]) if row.get("stats_json") else []
