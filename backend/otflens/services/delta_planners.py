"""Read-only what-if planners for Delta Lake tables: scan pruning, OPTIMIZE, VACUUM and DELETE impact.

All results are simulations from the transaction log (and, for VACUUM, an optional object listing). Nothing is rewritten or deleted.
Pruning is deliberately conservative: when statistics cannot prove a file is irrelevant it is kept.
"""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from otflens.errors import OtfLensError, ValidationFailed
from otflens.formats.delta import DeltaFile, DeltaTableHandle
from otflens.services.delta import (
    HOUR_MS,
    ObjectListing,
    list_table_objects,
    object_key,
    parse_interval_hours,
    partition_key,
    target_file_bytes,
)
from otflens.storage.base import AuthorizedStorage

OPS = {"eq", "ne", "lt", "le", "gt", "ge", "in", "is_null", "not_null"}
STRING_STAT_LIMIT = 32  # Delta truncates string statistics; a value this long may be a truncated bound
DEFAULT_RETENTION_HOURS = 168.0
DV_REWRITE_RATIO = 0.05  # Delta rewrites a file on its own once this share of its rows is deleted (the default of delta.optimize.maxDeletedRowsRatio)
SCAN_DISCLAIMER = ("Estimate from partition values and file statistics only. Engines may prune more (row-group statistics, Bloom filters, runtime filters) "
                   "or less, and files without statistics are always kept.")
INT_TYPES = {"byte", "short", "integer", "long"}
FLOAT_TYPES = {"float", "double"}


# ----------------------------------------------------------------------------- typed values
def _to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def convert_value(type_name: str, raw: Any) -> Any:
    """Convert a user, partition or statistics value to a comparable Python value. Raises ValueError when not possible."""
    t = type_name.lower()
    if t in INT_TYPES:
        if isinstance(raw, bool):
            raise ValueError("boolean is not an integer")
        return int(raw) if isinstance(raw, int) else int(str(raw).strip())
    if t in FLOAT_TYPES:
        return float(raw)
    if t.startswith("decimal"):
        try:
            return Decimal(str(raw).strip())
        except InvalidOperation as exc:
            raise ValueError("invalid decimal") from exc
    if t == "string":
        return str(raw)
    if t == "boolean":
        s = str(raw).strip().lower()
        if s not in ("true", "false"):
            raise ValueError("invalid boolean")
        return s == "true"
    if t == "date":
        return date.fromisoformat(str(raw).strip()[:10])
    if t in ("timestamp", "timestamp_ntz"):
        return _to_utc(datetime.fromisoformat(str(raw).strip().replace(" ", "T", 1) if "T" not in str(raw) else str(raw).strip()))
    raise ValueError(f"unsupported type {type_name}")


def _safe(type_name: str, raw: Any) -> Any | None:
    try:
        return convert_value(type_name, raw)
    except (ValueError, TypeError, OverflowError):
        return None


def _leaf_columns(handle: DeltaTableHandle) -> dict[str, str]:
    out = {}
    for path, f in handle.schemas[-1].flat().values():
        if not f.children and not f.type.startswith(("array<", "map<", "struct<")):
            out[path] = f.type
    return out


def normalize_predicates(handle: DeltaTableHandle, predicates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    leaf = _leaf_columns(handle)
    physical = handle.physical_columns()
    partition_cols = set(handle.partition_columns[-1])
    out = []
    for p in predicates:
        op = p.get("op")
        if op not in OPS:
            raise ValidationFailed(f"Unsupported operator '{op}'", hint=f"Use one of {sorted(OPS)}")
        col = p.get("column")
        if col not in leaf:
            raise ValidationFailed(f"Unknown or non-scalar column '{col}'", hint=f"Columns: {', '.join(sorted(leaf))}")
        ctype = leaf[col]
        item: dict[str, Any] = {"column": col, "op": op, "type": ctype, "physical": physical.get(col, col), "partition": col in partition_cols}
        if op in ("is_null", "not_null"):
            out.append(item)
            continue
        raw = p.get("value")
        if raw is None or raw == "" or raw == []:
            raise ValidationFailed(f"A value is required for '{col}'")
        raws = raw if isinstance(raw, list) else [x.strip() for x in str(raw).split(",")] if op == "in" else [raw]
        try:
            values = [convert_value(ctype, r) for r in raws]
        except (ValueError, TypeError) as exc:
            raise ValidationFailed(f"Value for '{col}' is not valid for type {ctype}", hint="Use ISO formats for dates and timestamps.") from exc
        item.update(values=values, value=values[0], raw=raws if op == "in" else raws[0])
        out.append(item)
    return out


# ----------------------------------------------------------------------------- predicate evaluation
NONE, SOME, ALL = "none", "some", "all"


def _scalar_matches(op: str, v: Any, pred: dict[str, Any]) -> bool:
    if v is None:
        return op == "is_null"
    if op == "is_null":
        return False
    if op == "not_null":
        return True
    try:
        if op == "eq":
            return bool(v == pred["value"])
        if op == "ne":
            return bool(v != pred["value"])
        if op == "lt":
            return bool(v < pred["value"])
        if op == "le":
            return bool(v <= pred["value"])
        if op == "gt":
            return bool(v > pred["value"])
        if op == "ge":
            return bool(v >= pred["value"])
        if op == "in":
            return v in pred["values"]
    except TypeError:
        return True
    return True


def _partition_class(pred: dict[str, Any], f: DeltaFile) -> tuple[str, str | None]:
    if pred["physical"] not in f.partition and pred["column"] not in f.partition:
        return SOME, None
    raw = f.partition.get(pred["physical"], f.partition.get(pred["column"]))
    if raw is None or (raw == "" and pred["type"] != "string"):
        value = None
    else:
        value = _safe(pred["type"], raw)
        if value is None:
            return SOME, None  # unparsable partition value: cannot decide
    if _scalar_matches(pred["op"], value, pred):
        return ALL, None
    return NONE, f"partition {pred['column']}={raw if raw is not None else 'NULL'} does not satisfy {pred['op']}"


def _stat(block: Any, path: str) -> Any:
    cur = block
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _stats_class(pred: dict[str, Any], f: DeltaFile) -> tuple[str, str | None]:
    stats = f.stats
    if stats is None:
        return SOME, None
    ctype, op = pred["type"], pred["op"]
    n = f.num_records
    nulls = _stat(stats.get("nullCount"), pred["physical"])
    nulls = nulls if type(nulls) is int else None
    all_null = nulls is not None and n is not None and n > 0 and nulls == n
    no_nulls = nulls == 0
    if op == "is_null":
        return (NONE, "no nulls in file statistics") if no_nulls else ((ALL, None) if all_null else (SOME, None))
    if op == "not_null":
        return (NONE, "all values are null") if all_null else ((ALL, None) if no_nulls else (SOME, None))
    if all_null:
        return NONE, "all values are null"
    raw_min, raw_max = _stat(stats.get("minValues"), pred["physical"]), _stat(stats.get("maxValues"), pred["physical"])
    mn = _safe(ctype, raw_min) if raw_min is not None else None
    mx = _safe(ctype, raw_max) if raw_max is not None else None
    if mx is not None and ctype.lower() in ("timestamp", "timestamp_ntz"):
        mx = mx + timedelta(milliseconds=1)  # statistics truncate to milliseconds
    is_string = ctype.lower() == "string"
    # an upper bound that may be a truncated string prefix cannot prove anything, so it is dropped here instead of being checked later
    mx_ok = mx if mx is not None and not (is_string and len(str(raw_max)) >= STRING_STAT_LIMIT) else None
    exact = not is_string  # string bounds may be truncated, so they never prove that all rows match
    values = pred.get("values") or []
    v = pred.get("value")
    try:
        if op == "eq":
            if mn is not None and v < mn:
                return NONE, f"{pred['column']} min {raw_min} > {pred['raw']}"
            if mx_ok is not None and v > mx_ok:
                return NONE, f"{pred['column']} max {raw_max} < {pred['raw']}"
            if exact and mn is not None and mx is not None and mn == mx == v and no_nulls:
                return ALL, None
        elif op == "ne":
            if exact and mn is not None and mn == mx == v:
                return NONE, f"every value equals {pred['raw']}"
            if exact and mn is not None and mx is not None and (v < mn or v > mx) and no_nulls:
                return ALL, None
        elif op == "lt":
            if mn is not None and mn >= v:
                return NONE, f"{pred['column']} min {raw_min} >= {pred['raw']}"
            if exact and mx is not None and mx < v and no_nulls:
                return ALL, None
        elif op == "le":
            if mn is not None and mn > v:
                return NONE, f"{pred['column']} min {raw_min} > {pred['raw']}"
            if exact and mx is not None and mx <= v and no_nulls:
                return ALL, None
        elif op == "gt":
            if mx_ok is not None and mx_ok <= v:
                return NONE, f"{pred['column']} max {raw_max} <= {pred['raw']}"
            if exact and mn is not None and mn > v and no_nulls:
                return ALL, None
        elif op == "ge":
            if mx_ok is not None and mx_ok < v:
                return NONE, f"{pred['column']} max {raw_max} < {pred['raw']}"
            if exact and mn is not None and mn >= v and no_nulls:
                return ALL, None
        elif op == "in":
            if mn is not None and all(x < mn or (mx_ok is not None and x > mx_ok) for x in values):
                return NONE, f"no listed value lies within [{raw_min}, {raw_max}]"
            if exact and mn is not None and mn == mx and mn in values and no_nulls:
                return ALL, None
    except TypeError:
        return SOME, None
    return SOME, None


def classify_file(preds: list[dict[str, Any]], f: DeltaFile) -> tuple[str, str, str | None]:
    """(class, stage, reason): ``none`` is proven irrelevant, ``all`` is proven fully matching, otherwise ``some``."""
    all_match = True
    for pred in preds:
        if pred["partition"]:
            cls, reason = _partition_class(pred, f)
            stage = "partition"
            if cls == SOME:  # fall back to statistics, which partition columns normally lack
                cls, reason = _stats_class(pred, f)
                stage = "statistics"
        else:
            cls, reason = _stats_class(pred, f)
            stage = "statistics"
        if cls == NONE:
            return NONE, stage, reason
        if cls != ALL:
            all_match = False
    return (ALL if all_match else SOME), "", None


# ----------------------------------------------------------------------------- scan planning
def plan_scan(handle: DeltaTableHandle, predicates: list[dict[str, Any]], version: str | int | None = None) -> dict[str, Any]:
    v = handle.resolve_version(version)
    live = list(handle.state_at(v)[0].values())
    preds = normalize_predicates(handle, predicates)
    skipped = {"partition": [0, 0], "statistics": [0, 0]}
    samples: list[dict[str, Any]] = []
    remaining: list[DeltaFile] = []
    for f in live:
        cls, stage, reason = classify_file(preds, f)
        if cls == NONE:
            skipped[stage][0] += 1
            skipped[stage][1] += f.size or 0
            if len(samples) < 50:
                samples.append({"path": f.path, "stage": stage, "reason": reason})
        else:
            remaining.append(f)
    total_bytes = sum(f.size or 0 for f in live)
    rem_bytes = sum(f.size or 0 for f in remaining)
    dv_remaining = [f for f in remaining if f.dv]
    return {
        "version": str(v), "total_candidate_files": len(live), "total_bytes": total_bytes, "total_records": sum(f.logical_records or 0 for f in live),
        "skipped_by_partition": {"files": skipped["partition"][0], "bytes": skipped["partition"][1]},
        "skipped_by_statistics": {"files": skipped["statistics"][0], "bytes": skipped["statistics"][1]},
        "remaining": {"files": len(remaining), "bytes": rem_bytes, "records": sum(f.logical_records or 0 for f in remaining)},
        "files_without_statistics": sum(1 for f in live if f.stats is None),
        "remaining_files_with_deletion_vectors": len(dv_remaining), "remaining_deleted_rows": sum(f.dv.cardinality for f in dv_remaining if f.dv),
        "estimated_bytes_scanned": rem_bytes, "estimated_bytes_saved": total_bytes - rem_bytes,
        "pruning_ratio": (1 - rem_bytes / total_bytes) if total_bytes else 0.0, "skipped_samples": samples, "disclaimer": SCAN_DISCLAIMER,
    }


# ----------------------------------------------------------------------------- OPTIMIZE (compaction)
def plan_compaction(handle: DeltaTableHandle, *, version: str | int | None = None, target_bytes: int | None = None, min_file_bytes: int | None = None,
                    min_input_files: int = 2, dv_rewrite_ratio: float = DV_REWRITE_RATIO, partitions_listed: int = 50) -> dict[str, Any]:
    v = handle.resolve_version(version)
    live = list(handle.state_at(v)[0].values())
    target = target_bytes or target_file_bytes(handle)
    min_file = min_file_bytes or target
    if min_input_files < 2:
        raise ValidationFailed("min_input_files must be at least 2", hint="A bin with a single file gains nothing from compaction.")
    by_part: dict[str, list[DeltaFile]] = {}
    for f in live:
        by_part.setdefault(partition_key(handle, f) or "(unpartitioned)", []).append(f)
    plan_rows: list[dict[str, Any]] = []
    files_in = bytes_in = files_out = bytes_out = skipped_single = dv_in = 0
    for part, files in by_part.items():
        cand = sorted((f for f in files if (f.size or 0) < min_file), key=lambda f: f.size or 0)
        bins: list[list[DeltaFile]] = []
        cur: list[DeltaFile] = []
        cur_bytes = 0
        for f in cand:
            if cur and cur_bytes + (f.size or 0) > target:
                bins.append(cur)
                cur, cur_bytes = [], 0
            cur.append(f)
            cur_bytes += f.size or 0
        if cur:
            bins.append(cur)
        # a lone file is still rewritten when enough of its rows are deleted: that is how deleted rows are physically removed
        used = [b for b in bins if len(b) >= min_input_files or (len(b) == 1 and (b[0].deleted_ratio or 0) > dv_rewrite_ratio)]
        skipped_single += len(bins) - len(used)
        if not used:
            continue
        p_in = [f for b in used for f in b]
        p_bytes_in = sum(f.size or 0 for f in p_in)
        p_bytes_out = sum(int((f.size or 0) * (1 - (f.deleted_ratio or 0))) for f in p_in)
        plan_rows.append({"partition": part, "files_before": len(files), "files_rewritten": len(p_in), "files_written": len(used), "bytes_rewritten": p_bytes_in,
                          "files_after": len(files) - len(p_in) + len(used)})
        files_in += len(p_in)
        bytes_in += p_bytes_in
        files_out += len(used)
        bytes_out += p_bytes_out
        dv_in += sum(1 for f in p_in if f.dv)
    total_files, total_bytes = len(live), sum(f.size or 0 for f in live)
    plan_rows.sort(key=lambda r: -r["files_rewritten"])
    return {
        "version": str(v), "target_bytes": target, "min_file_bytes": min_file, "min_input_files": min_input_files,
        "files_before": total_files, "files_after": total_files - files_in + files_out, "files_rewritten": files_in, "files_written": files_out,
        "bytes_rewritten": bytes_in, "estimated_bytes_written": bytes_out, "table_bytes": total_bytes,
        "rewrite_fraction": (bytes_in / total_bytes) if total_bytes else 0.0, "partitions_affected": len(plan_rows), "partitions_total": len(by_part),
        "single_file_bins_skipped": skipped_single, "rewritten_files_with_deletion_vectors": dv_in, "partitions": plan_rows[:partitions_listed],
        "already_compact": files_in == 0, "deletion_vector_rewrite_ratio": dv_rewrite_ratio,
        "notes": ["Delta OPTIMIZE rewrites small files into larger ones; this plan packs files per partition with a first-fit strategy.",
                  "Files carrying deletion vectors would have their deleted rows physically removed when rewritten." if dv_in else "No rewritten file carries a deletion vector."],
        "disclaimer": "Estimate: assumes output size equals input size minus deleted rows. Real output depends on compression, clustering (Z-ORDER) and engine settings.",
    }


# ----------------------------------------------------------------------------- VACUUM
def plan_vacuum(handle: DeltaTableHandle, storage: AuthorizedStorage | None, *, retention_hours: float | None = None, use_listing: bool = True,
                max_objects: int = 1_000_000, now_ms: int | None = None, sample_size: int = 100, listing: ObjectListing | None = None) -> dict[str, Any]:
    cfg_hours = parse_interval_hours(handle.config_at(handle.latest_version).get("delta.deletedFileRetentionDuration"))
    hours = retention_hours if retention_hours is not None else (cfg_hours if cfg_hours is not None else DEFAULT_RETENTION_HOURS)
    if hours < 0:
        raise ValidationFailed("retention_hours must not be negative")
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    cutoff = now - int(hours * HOUR_MS)
    tombs = handle.tombstones
    expired = {p: t for p, t in tombs.items() if (t.deletion_timestamp or 0) < cutoff}
    retained = {p: t for p, t in tombs.items() if p not in expired}
    warnings: list[str] = []
    if hours < DEFAULT_RETENTION_HOURS:
        warnings.append(f"Retention of {hours:g} hours is below the 168-hour default; Delta blocks this unless its retention check is disabled, "
                        "and concurrent readers or time travel can fail.")
    if cfg_hours is not None and hours < cfg_hours:
        warnings.append(f"The table's delta.deletedFileRetentionDuration is {cfg_hours:g} hours; a shorter VACUUM retention is rejected by default.")

    found = None
    deletable: list[dict[str, Any]] = []
    if use_listing and storage is not None:
        found = listing or list_table_objects(handle, storage, max_objects=max_objects)
    if found is not None and found.error is None and not found.truncated:
        valid = {object_key(f.uri) for f in handle.live.values()} | {object_key(t.uri) for t in retained.values()}
        for f in handle.live.values():
            if f.dv is not None and f.dv.storage_type == "u":
                try:
                    p = f.dv.resolve_path(handle.location)
                    if p:
                        valid.add(object_key(p))
                except OtfLensError:
                    continue
        expired_keys = {object_key(t.uri): t for t in expired.values()}
        for k, obj in found.objects.items():
            if k in valid or not obj.mtime_ms or obj.mtime_ms >= cutoff:
                continue
            deletable.append({"path": obj.path, "size_bytes": obj.size, "mtime_ms": obj.mtime_ms, "reason": "removed from table" if k in expired_keys else "not referenced by the table",
                              "log_path": expired_keys[k].path if k in expired_keys else None})
        mode = "listing"
    else:
        mode = "log_only"
        if found is not None:
            warnings.append(f"Object listing unavailable ({found.error or 'too many objects'}); estimating from removed files in the log only.")
        deletable = [{"path": t.uri, "size_bytes": t.size, "mtime_ms": None, "reason": "removed from table", "log_path": t.path} for t in expired.values()]
        warnings.append("Without an object listing, files never referenced by the log and files already deleted cannot be accounted for.")

    lifecycle = handle.lifecycle()
    affected: set[int] = set()
    loaded = {int(x.version_id) for x in handle.versions}
    for d in deletable:
        log_path = d.get("log_path")
        for start, end in lifecycle.get(log_path, []) if log_path else []:
            affected.update(x for x in loaded if x >= start and (end is None or x < end))
    next_expiry = min(((t.deletion_timestamp or 0) + int(hours * HOUR_MS) for t in retained.values()), default=None)
    deletable_bytes = sum(d["size_bytes"] or 0 for d in deletable)
    return {
        "mode": mode, "retention_hours": hours, "configured_retention_hours": cfg_hours, "cutoff_ms": cutoff, "now_ms": now,
        "deletable_files": len(deletable), "deletable_bytes": deletable_bytes, "by_reason": {r: sum(1 for d in deletable if d["reason"] == r) for r in {d["reason"] for d in deletable}},
        "samples": sorted(deletable, key=lambda d: -(d["size_bytes"] or 0))[:sample_size],
        "removed_files_in_log": len(tombs), "removed_files_past_retention": len(expired), "removed_files_within_retention": len(retained),
        "removed_bytes_within_retention": sum(t.size or 0 for t in retained.values()), "next_files_become_deletable_ms": next_expiry,
        "time_travel_impact": {"versions_that_become_unreadable": len(affected), "affected_versions": sorted(affected)[:100],
                               "oldest_affected": min(affected) if affected else None, "newest_affected": max(affected) if affected else None,
                               "earliest_fully_readable_version": (max(affected) + 1) if affected else handle.first_version,
                               "current_version_readable": handle.latest_version not in affected},
        "warnings": warnings,
        "disclaimer": "Simulation: Delta VACUUM removes files that are not referenced and are older than the retention threshold. It cannot be undone; "
                      "run VACUUM ... DRY RUN in your engine to confirm before deleting.",
    }


# ----------------------------------------------------------------------------- DELETE impact
def analyze_delete_impact(handle: DeltaTableHandle, predicates: list[dict[str, Any]], version: str | int | None = None, sample_size: int = 100) -> dict[str, Any]:
    v = handle.resolve_version(version)
    live = list(handle.state_at(v)[0].values())
    preds = normalize_predicates(handle, predicates)
    cfg = handle.config_at(handle.latest_version)
    features = set(handle.protocol.get("readerFeatures") or []) | set(handle.protocol.get("writerFeatures") or [])
    dv_enabled = "deletionVectors" in features and cfg.get("delta.enableDeletionVectors", "false").lower() == "true"
    dropped: list[DeltaFile] = []
    partial: list[DeltaFile] = []
    untouched = 0
    for f in live:
        cls, _, _ = classify_file(preds, f) if preds else (ALL, "", None)
        if cls == ALL:
            dropped.append(f)
        elif cls == SOME:
            partial.append(f)
        else:
            untouched += 1
    rows_dropped = sum(f.logical_records or 0 for f in dropped)
    rows_partial = sum(f.logical_records or 0 for f in partial)
    unknown_rows = sum(1 for f in dropped + partial if f.logical_records is None)
    mode = "deletion_vectors" if dv_enabled else "copy_on_write"
    rewrite_bytes = 0 if dv_enabled else sum(f.size or 0 for f in partial)

    def item(f: DeltaFile) -> dict[str, Any]:
        return {"path": f.path, "size_bytes": f.size, "records": f.logical_records, "partition": handle.logical_partition(f), "has_deletion_vector": f.dv is not None}

    return {
        "version": str(v), "predicates": len(preds), "mode": mode, "deletion_vectors_enabled": dv_enabled, "total_files": len(live),
        "files_untouched": untouched,
        "files_dropped": {"files": len(dropped), "bytes": sum(f.size or 0 for f in dropped), "rows": rows_dropped},
        "files_possibly_affected": {"files": len(partial), "bytes": sum(f.size or 0 for f in partial), "rows": rows_partial},
        "rows_deleted_lower_bound": rows_dropped, "rows_deleted_upper_bound": rows_dropped + rows_partial,
        "bytes_to_rewrite": rewrite_bytes, "files_with_existing_deletion_vectors": sum(1 for f in dropped + partial if f.dv),
        "files_with_unknown_row_counts": unknown_rows,
        "dropped_samples": [item(f) for f in dropped[:sample_size]], "possibly_affected_samples": [item(f) for f in partial[:sample_size]],
        "explanation": (
            "Files whose partition values or statistics prove every row matches are removed by a metadata-only commit. "
            + ("Files that may contain matching rows would receive a deletion vector, so no data is rewritten now."
               if dv_enabled else "Files that may contain matching rows would be rewritten without the deleted rows (copy-on-write).")),
        "disclaimer": "Simulation from partition values and statistics. The exact rows removed are only known when the engine evaluates the predicate.",
    }


