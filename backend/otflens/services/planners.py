"""Read-only what-if planners: scan planning, snapshot retention, compaction and delete impact.

Everything here is a *simulation* computed from metadata. Nothing rewrites, expires or deletes data.
"""

from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from typing import Any

from otflens.errors import ValidationFailed
from otflens.formats.iceberg import transforms as tf
from otflens.formats.iceberg.index import FileFilter
from otflens.formats.iceberg.plugin import IcebergTableHandle
from otflens.formats.iceberg.types import comparable
from otflens.services.analysis import DEFAULT_THRESHOLDS, target_file_bytes

DAY_MS = 86_400_000
OPS = {"eq", "ne", "lt", "le", "gt", "ge", "in", "is_null", "not_null"}
DISCLAIMER = ("Estimate from table metadata only (partition values, column bounds and null counts). "
              "A real query engine may prune more (page indexes, bloom filters, runtime filters) or less.")


# ============================================================================ scan planning
def _normalize_predicates(handle: IcebergTableHandle, predicates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    schema = handle.md.current_schema
    by_name = {path: (fid, f) for fid, (path, f) in (schema.flat().items() if schema else [])}
    out = []
    for p in predicates:
        op = p.get("op")
        if op not in OPS:
            raise ValidationFailed(f"Unsupported operator '{op}'", hint=f"Use one of {sorted(OPS)}")
        col = p.get("column")
        if col not in by_name:
            raise ValidationFailed(f"Unknown column '{col}'", hint=f"Columns: {', '.join(sorted(by_name))}")
        fid, f = by_name[col]
        val = p.get("value")
        if op == "in":
            vals = val if isinstance(val, list) else [x.strip() for x in str(val).split(",")]
            conv = [comparable(f.type, v) for v in vals]
            if any(c is None for c in conv):
                raise ValidationFailed(f"Value(s) for '{col}' are not valid for type {f.type}")
            out.append({"column": col, "field_id": fid, "type": f.type, "op": op, "values": conv, "raw": vals})
        elif op in ("is_null", "not_null"):
            out.append({"column": col, "field_id": fid, "type": f.type, "op": op})
        else:
            c = comparable(f.type, val)
            if c is None:
                raise ValidationFailed(f"Value '{val}' is not valid for column '{col}' of type {f.type}")
            out.append({"column": col, "field_id": fid, "type": f.type, "op": op, "value": c, "raw": val})
    return out


def _partition_prunes(pred: dict[str, Any], spec_fields, partition: dict[str, Any]) -> str | None:
    """Return a reason when partition values prove the file cannot match."""
    for pf in spec_fields:
        if pf.source_id != pred["field_id"] or pf.name not in partition:
            continue
        pv = partition[pf.name]
        t = pf.transform
        op = pred["op"]
        if pv is None:
            if op in ("eq", "in", "lt", "le", "gt", "ge"):
                return f"partition {pf.name} is null"
            continue
        vals = pred.get("values") or ([pred["value"]] if "value" in pred else [])
        ptype = pred["type"]
        if t == "identity":
            pvc = comparable(ptype, pv)
            if _fails(op, pvc, pred.get("value"), pred.get("values"), pvc, pvc):
                return f"identity partition {pf.name}={pv}"
        elif t in ("year", "month", "day", "hour"):
            stored = tf.partition_value_as_int(pv, t if t == "day" else "x")
            if stored is None:
                continue
            proj: list[Any] = [tf.temporal(v, t) for v in vals]
            if any(x is None for x in proj):
                continue
            if op == "eq" and stored != proj[0]:
                return f"{t}({pred['column']})={stored} != {proj[0]}"
            if op == "in" and stored not in proj:
                return f"{t}({pred['column']})={stored} not in predicate"
            if op in ("lt", "le") and stored > proj[0]:
                return f"{t}({pred['column']})={stored} > {proj[0]}"
            if op in ("gt", "ge") and stored < proj[0]:
                return f"{t}({pred['column']})={stored} < {proj[0]}"
        elif t.startswith("bucket["):
            n = int(t[7:-1])
            if op in ("eq", "in"):
                buckets: list[Any] = [tf.bucket(v, ptype, n) for v in vals]
                if all(b is not None for b in buckets):
                    try:
                        stored = int(pv)
                    except (TypeError, ValueError):
                        continue
                    if stored not in buckets:
                        return f"bucket[{n}]({pred['column']})={stored} not in {sorted(set(buckets))}"
        elif t.startswith("truncate["):
            w = int(t[9:-1])
            if op in ("eq", "in", "lt", "le", "gt", "ge"):
                tv = [tf.truncate(v, w, ptype) for v in vals]
                if any(x is None for x in tv):
                    continue
                stored = comparable(ptype, pv)
                if op == "eq" and stored != tv[0]:
                    return f"truncate[{w}] partition {pv} != {tv[0]}"
                if op == "in" and stored not in tv:
                    return f"truncate[{w}] partition {pv} not in predicate"
                if op in ("lt", "le") and stored > tv[0]:
                    return f"truncate[{w}] partition {pv} > {tv[0]}"
                if op in ("gt", "ge") and stored < tv[0]:
                    return f"truncate[{w}] partition {pv} < {tv[0]}"
    return None


def _fails(op: str, v: Any, value: Any, values: list | None, lo: Any, hi: Any) -> bool:
    """True when [lo, hi] cannot contain a match (v kept for the identity case)."""
    try:
        if op == "eq":
            return value < lo or value > hi
        if op == "in":
            return all(x < lo or x > hi for x in (values or []))
        if op == "lt":
            return lo >= value
        if op == "le":
            return lo > value
        if op == "gt":
            return hi <= value
        if op == "ge":
            return hi < value
        if op == "ne":
            return lo == hi == value
    except TypeError:
        return False
    return False


def _bounds_prune(pred: dict[str, Any], stats: dict[int, dict[str, Any]]) -> str | None:
    s = stats.get(pred["field_id"])
    if s is None:
        return None
    op = pred["op"]
    if op == "is_null":
        if s.get("null_count") == 0:
            return f"{pred['column']} has no nulls in file"
        return None
    if op == "not_null":
        if s.get("value_count") is not None and s.get("null_count") is not None and s["null_count"] >= s["value_count"] > 0:
            return f"{pred['column']} is entirely null in file"
        return None
    lo_raw, hi_raw = s.get("lower_bound"), s.get("upper_bound")
    if lo_raw is None or hi_raw is None:
        return None
    lo, hi = comparable(pred["type"], lo_raw), comparable(pred["type"], hi_raw)
    if lo is None or hi is None:
        return None
    if _fails(pred["op"], None, pred.get("value"), pred.get("values"), lo, hi):
        return f"{pred['column']} bounds [{lo_raw}, {hi_raw}] exclude predicate"
    return None


def _delete_index(idx, snapshot_id: int) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in idx.iter_live(snapshot_id, ["position_delete", "equality_delete", "deletion_vector"]):
        out[r["partition_key"] or ""].append({k: r[k] for k in ("path", "file_type", "seq", "ref_file", "spec_id", "records", "size")})
    return out


def applicable_deletes(data_row, deletes_by_partition: dict[str, list[dict[str, Any]]], unpartitioned_global: bool = True) -> list[dict[str, Any]]:
    """Delete files that apply to a data file by the Iceberg rules (partition scope + sequence numbers)."""
    cand = deletes_by_partition.get(data_row["partition_key"] or "", [])
    seq = data_row["seq"] if data_row["seq"] is not None else 0
    out = []
    for d in cand:
        dseq = d["seq"] if d["seq"] is not None else 0
        if d["file_type"] == "equality_delete":
            if seq < dseq:
                out.append(d)
        elif d["file_type"] == "deletion_vector":
            if d["ref_file"] == data_row["path"]:
                out.append(d)
        else:  # position deletes
            if seq <= dseq and (d["ref_file"] is None or d["ref_file"] == data_row["path"]):
                out.append(d)
    return out


def plan_scan(handle: IcebergTableHandle, predicates: list[dict[str, Any]], *, snapshot_id: str | None = None, limit_samples: int = 50) -> dict[str, Any]:
    snap = handle.resolve_snapshot(snapshot_id)
    if snap is None:
        raise ValidationFailed("Table has no snapshot to plan a scan against")
    preds = _normalize_predicates(handle, predicates)
    idx = handle.ensure_index()
    specs = {s.spec_id: s.fields for s in handle.md.specs}
    deletes = _delete_index(idx, snap.snapshot_id)
    total = {"files": 0, "bytes": 0, "records": 0}
    part_skipped = {"files": 0, "bytes": 0}
    bounds_skipped = {"files": 0, "bytes": 0}
    remaining = {"files": 0, "bytes": 0, "records": 0}
    applicable: dict[str, dict[str, Any]] = {}
    samples: list[dict[str, Any]] = []
    unpruned_reasons: dict[str, int] = defaultdict(int)
    for r in idx.iter_live(snap.snapshot_id, ["data"]):
        total["files"] += 1
        total["bytes"] += r["size"] or 0
        total["records"] += r["records"] or 0
        part = json.loads(r["partition_json"]) if r["partition_json"] else {}
        reason = None
        for p in preds:
            reason = _partition_prunes(p, specs.get(r["spec_id"], []), part)
            if reason:
                break
        if reason:
            part_skipped["files"] += 1
            part_skipped["bytes"] += r["size"] or 0
            if len(samples) < limit_samples:
                samples.append({"path": r["path"], "stage": "partition", "reason": reason})
            continue
        stats = {c["field_id"]: c for c in json.loads(r["stats_json"])} if r["stats_json"] else {}
        for p in preds:
            reason = _bounds_prune(p, stats)
            if reason:
                break
        if reason:
            bounds_skipped["files"] += 1
            bounds_skipped["bytes"] += r["size"] or 0
            if len(samples) < limit_samples:
                samples.append({"path": r["path"], "stage": "column_bounds", "reason": reason})
            continue
        if not stats and any(p["op"] not in () for p in preds):
            unpruned_reasons["file has no column metrics, cannot be pruned by bounds"] += 1
        remaining["files"] += 1
        remaining["bytes"] += r["size"] or 0
        remaining["records"] += r["records"] or 0
        for d in applicable_deletes(r, deletes):
            applicable[d["path"] + "@" + str(d.get("ref_file"))] = d
    by_type: dict[str, int] = defaultdict(int)
    for d in applicable.values():
        by_type[d["file_type"]] += 1
    return {
        "snapshot_id": str(snap.snapshot_id), "predicates": [{k: v for k, v in p.items() if k not in ("field_id", "values")} for p in preds],
        "total_candidate_files": total["files"], "total_bytes": total["bytes"], "total_records": total["records"],
        "skipped_by_partition": part_skipped, "skipped_by_column_bounds": bounds_skipped, "remaining": remaining,
        "estimated_bytes_scanned": remaining["bytes"], "estimated_bytes_saved": total["bytes"] - remaining["bytes"],
        "pruning_ratio": round(1 - remaining["files"] / total["files"], 4) if total["files"] else 0.0,
        "applicable_delete_files": {"total": len(applicable), "by_type": dict(by_type), "bytes": sum(d["size"] or 0 for d in applicable.values())},
        "skipped_samples": samples, "notes": dict(unpruned_reasons), "estimate": True, "disclaimer": DISCLAIMER,
    }


# ============================================================================ retention
def plan_retention(handle: IcebergTableHandle, rules: dict[str, Any], *, now_ms: int | None = None) -> dict[str, Any]:
    """Simulate expire_snapshots semantics.

    rules: {min_snapshots_to_keep, max_snapshot_age_ms | max_age_days, keep_last_n, keep_days,
            refs: {name: {min_snapshots_to_keep, max_snapshot_age_ms, max_ref_age_ms}}, default_max_ref_age_ms}
    """
    md = handle.md
    now = now_ms or int(time.time() * 1000)
    props = md.properties
    d_age = rules.get("max_snapshot_age_ms")
    if d_age is None and rules.get("max_age_days") is not None:
        d_age = int(rules["max_age_days"] * DAY_MS)
    if d_age is None and rules.get("keep_days") is not None:
        d_age = int(rules["keep_days"] * DAY_MS)
    if d_age is None:
        d_age = int(props.get("history.expire.max-snapshot-age-ms", 5 * DAY_MS))
    d_min = rules.get("min_snapshots_to_keep") or rules.get("keep_last_n") or int(props.get("history.expire.min-snapshots-to-keep", 1))
    d_ref_age = rules.get("default_max_ref_age_ms")
    ref_rules = rules.get("refs", {})
    retained: dict[int, list[str]] = defaultdict(list)
    expired_refs: list[dict[str, Any]] = []
    by_id = {s.snapshot_id: s for s in md.snapshots}
    for name, ref in md.refs.items():
        snap = by_id.get(ref.get("snapshot-id") or -1)
        rr = ref_rules.get(name, {})
        max_ref_age = rr.get("max_ref_age_ms", ref.get("max-ref-age-ms", d_ref_age))
        if snap is None:
            continue
        if name != "main" and max_ref_age is not None and now - snap.timestamp_ms > max_ref_age:
            expired_refs.append({"ref": name, "type": ref.get("type"), "snapshot_id": str(snap.snapshot_id), "age_ms": now - snap.timestamp_ms, "max_ref_age_ms": max_ref_age})
            continue
        if ref.get("type") == "tag":
            retained[snap.snapshot_id].append(f"tag:{name}")
            continue
        min_keep = rr.get("min_snapshots_to_keep", ref.get("min-snapshots-to-keep", d_min))
        max_age = rr.get("max_snapshot_age_ms", ref.get("max-snapshot-age-ms", d_age))
        for i, s in enumerate(md.ancestry(snap.snapshot_id)):
            if i == 0:
                retained[s.snapshot_id].append(f"head of branch:{name}")
            elif i < (min_keep or 1):
                retained[s.snapshot_id].append(f"branch:{name} min-snapshots-to-keep ({min_keep})")
            elif now - s.timestamp_ms <= max_age:
                retained[s.snapshot_id].append(f"branch:{name} within max-snapshot-age")
    if md.current_snapshot_id is not None:
        retained[md.current_snapshot_id].append("current snapshot")
    expire = [s for s in md.snapshots if s.snapshot_id not in retained]
    idx = handle.ensure_index()
    psm = idx.path_snapshot_map()
    exp_ids = {s.snapshot_id for s in expire}
    freed_files: list[tuple[str, int]] = []
    still_ref = 0
    for p, snaps in psm.items():
        if snaps & exp_ids:
            if snaps - exp_ids:
                still_ref += 1
            else:
                freed_files.append((p, 0))
    sizes = {r["path"]: (r["size"] or 0, r["file_type"]) for r in idx.rows("SELECT path, MAX(size) size, file_type FROM entries GROUP BY path")}
    freed_by_type: dict[str, dict[str, int]] = defaultdict(lambda: {"files": 0, "bytes": 0})
    for p, _ in freed_files:
        sz, ft = sizes.get(p, (0, "data"))
        freed_by_type[ft]["files"] += 1
        freed_by_type[ft]["bytes"] += sz
    # manifests and manifest lists that only expired snapshots use
    ret_ids = ",".join(str(int(i)) for i in retained) or "NULL"
    exp_list = ",".join(str(int(i)) for i in exp_ids) or "NULL"
    retained_manifests = {r["manifest"] for r in idx.rows(f"SELECT DISTINCT manifest FROM manifest_snapshots WHERE snapshot_id IN ({ret_ids})")}
    expired_manifests = {r["manifest"]: r for r in idx.rows(
        f"SELECT ms.manifest, m.length FROM manifest_snapshots ms JOIN manifests m ON m.path = ms.manifest WHERE ms.snapshot_id IN ({exp_list})")}
    freed_manifests = [m for m in expired_manifests if m not in retained_manifests]
    manifest_bytes = sum((expired_manifests[m]["length"] or 0) for m in freed_manifests)
    total_freed_files = sum(v["files"] for v in freed_by_type.values())
    total_freed_bytes = sum(v["bytes"] for v in freed_by_type.values()) + manifest_bytes
    return {
        "rules_applied": {"min_snapshots_to_keep": d_min, "max_snapshot_age_ms": d_age, "refs": ref_rules, "default_max_ref_age_ms": d_ref_age,
                          "source": "request overrides, falling back to table properties history.expire.*"},
        "total_snapshots": len(md.snapshots), "retained": [{"snapshot_id": str(k), "reasons": v} for k, v in sorted(retained.items(), key=lambda kv: -by_id[kv[0]].timestamp_ms)],
        "expire": [{"snapshot_id": str(s.snapshot_id), "timestamp_ms": s.timestamp_ms, "operation": s.summary.get("operation")} for s in expire],
        "expired_refs": expired_refs, "files_affected": {"data_and_delete_files": total_freed_files + 0, "by_type": dict(freed_by_type),
                                                         "manifests": len(freed_manifests), "manifest_lists": sum(1 for s in expire if s.manifest_list)},
        "files_still_referenced_by_retained_snapshots": still_ref, "estimated_bytes_freed": total_freed_bytes,
        "estimate": True,
        "notes": ["Simulation only; no snapshot is expired. Files referenced by retained snapshots or refs are never counted as freed.",
                  "Bytes freed counts live files that are referenced exclusively by expiring snapshots plus their now-unreferenced manifests; manifest-list sizes are not read."],
    }


def compare_retention_plans(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    ea, eb = {x["snapshot_id"] for x in a["expire"]}, {x["snapshot_id"] for x in b["expire"]}
    return {
        "only_in_a": sorted(ea - eb), "only_in_b": sorted(eb - ea), "both": sorted(ea & eb),
        "bytes_freed": {"a": a["estimated_bytes_freed"], "b": b["estimated_bytes_freed"], "delta": b["estimated_bytes_freed"] - a["estimated_bytes_freed"]},
        "files_affected": {"a": a["files_affected"]["data_and_delete_files"], "b": b["files_affected"]["data_and_delete_files"]},
    }


# ============================================================================ compaction
def plan_compaction(handle: IcebergTableHandle, *, target_bytes: int | None = None, min_input_files: int = 5, min_file_ratio: float = 0.75,
                    max_file_ratio: float = 1.8, delete_file_threshold: int = 2, snapshot_id: str | None = None, limit: int = 200) -> dict[str, Any]:
    snap = handle.resolve_snapshot(snapshot_id)
    if snap is None:
        raise ValidationFailed("Table has no snapshot")
    target = target_bytes or target_file_bytes(handle, DEFAULT_THRESHOLDS)
    if target <= 0:
        raise ValidationFailed("target file size must be positive")
    idx = handle.ensure_index()
    lo, hi = target * min_file_ratio, target * max_file_ratio
    deletes = _delete_index(idx, snap.snapshot_id)
    groups: dict[str, dict[str, Any]] = {}
    for r in idx.iter_live(snap.snapshot_id, ["data"]):
        g = groups.setdefault(r["partition_key"] or "", {"files": 0, "bytes": 0, "eligible": 0, "eligible_bytes": 0, "with_deletes": 0, "delete_refs": set(), "records": 0})
        g["files"] += 1
        g["bytes"] += r["size"] or 0
        g["records"] += r["records"] or 0
        size = r["size"] or 0
        ds = applicable_deletes(r, deletes)
        too_many_deletes = len(ds) >= delete_file_threshold
        if size < lo or size > hi or too_many_deletes:
            g["eligible"] += 1
            g["eligible_bytes"] += size
            if too_many_deletes:
                g["with_deletes"] += 1
        for d in ds:
            g["delete_refs"].add(d["path"])
    rows = []
    tot_in = tot_out = tot_files_in = 0
    for k, g in groups.items():
        will = g["eligible"] >= min_input_files or g["with_deletes"] > 0
        out_files = max(1, math.ceil(g["eligible_bytes"] / target)) if will and g["eligible"] else 0
        if will:
            tot_files_in += g["eligible"]
            tot_in += g["eligible_bytes"]
            tot_out += out_files
        rows.append({"partition": k or None, "files": g["files"], "bytes": g["bytes"], "eligible_files": g["eligible"], "eligible_bytes": g["eligible_bytes"],
                     "will_compact": will, "estimated_output_files": out_files, "files_reduced": (g["eligible"] - out_files) if will else 0,
                     "data_files_with_enough_deletes": g["with_deletes"], "delete_files_dropped": len(g["delete_refs"]) if will and g["with_deletes"] else 0})
    rows.sort(key=lambda x: (-x["files_reduced"], x["partition"] or ""))
    total_files = sum(g["files"] for g in groups.values())
    return {
        "snapshot_id": str(snap.snapshot_id), "target_file_bytes": target, "eligible_range_bytes": [int(lo), int(hi)], "min_input_files": min_input_files,
        "partitions": len(groups), "partitions_to_compact": sum(1 for r in rows if r["will_compact"]), "total_data_files": total_files,
        "eligible_files": tot_files_in, "estimated_output_files": tot_out, "file_count_after": total_files - tot_files_in + tot_out,
        "estimated_input_bytes": tot_in, "estimated_storage_impact": {
            "temporary_additional_bytes": tot_in, "steady_state_delta_bytes": 0,
            "note": "Compaction rewrites rows without changing logical size (compression ratios may differ); old files are freed only after snapshot expiration.",
        },
        "rows": rows[:limit], "rows_truncated": len(rows) > limit, "estimate": True,
        "notes": ["Simulation only; no data is rewritten. Mirrors rewrite_data_files defaults (min-file-size 75%, max-file-size 180%, min-input-files 5, delete-file-threshold)."],
    }


# ============================================================================ delete impact
def analyze_delete_impact(handle: IcebergTableHandle, storage=None, *, snapshot_id: str | None = None, limit: int = 100, scan_position_files: bool = True) -> dict[str, Any]:
    snap = handle.resolve_snapshot(snapshot_id)
    if snap is None:
        raise ValidationFailed("Table has no snapshot")
    idx = handle.ensure_index()
    deletes = _delete_index(idx, snap.snapshot_id)
    flat = [d for ds in deletes.values() for d in ds]
    if not flat:
        return {
            "snapshot_id": str(snap.snapshot_id),
            "total_data_files": sum(1 for _ in idx.iter_live(snap.snapshot_id, ["data"])),
            "total_data_files_with_deletes": 0,
            "ranked_files": [],
            "delete_files": {"total": 0, "position": 0, "equality": 0, "deletion_vectors": 0},
            "position_delete_files_scanned": 0,
            "unattributed_position_delete_rows": 0,
            "notes": ["No delete files in this snapshot."],
        }
    # exact per-file counts: deletion vectors (cardinality) and single-target position deletes come straight from metadata
    pos_counts: dict[str, int] = defaultdict(int)
    dv_counts: dict[str, int] = defaultdict(int)
    multi_target: list[dict[str, Any]] = []
    for d in flat:
        if d["file_type"] == "deletion_vector" and d["ref_file"]:
            dv_counts[d["ref_file"]] += d["records"] or 0
        elif d["file_type"] == "position_delete":
            if d["ref_file"]:
                pos_counts[d["ref_file"]] += d["records"] or 0
            else:
                multi_target.append(d)
    scanned_files = 0
    unscanned_rows = 0
    if multi_target:
        from otflens.readers.delete_files import inspect_position_deletes

        for d in multi_target:
            if storage is not None and scan_position_files:
                try:
                    res = inspect_position_deletes(storage, d["path"], max_rows=500_000)
                    for e in res["deletes_per_data_file"]:
                        pos_counts[e["file_path"]] += e["deleted_rows"]
                    scanned_files += 1
                    if res["scan_truncated"]:
                        unscanned_rows += res["total_rows"] - res["rows_scanned"]
                    continue
                except Exception:  # noqa: BLE001 - falls through to the unscanned estimate; reported in notes
                    pass
            unscanned_rows += d["records"] or 0
    eq_by_part: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for k, ds in deletes.items():
        eq_by_part[k] = [d for d in ds if d["file_type"] == "equality_delete"]
    ranked = []
    total_files = 0
    for r in idx.iter_live(snap.snapshot_id, ["data"]):
        total_files += 1
        p, dv = pos_counts.get(r["path"], 0), dv_counts.get(r["path"], 0)
        eqs = applicable_deletes(r, {r["partition_key"] or "": eq_by_part.get(r["partition_key"] or "", [])})
        if not (p or dv or eqs):
            continue
        known = p + dv
        records = r["records"] or 0
        ranked.append({
            "path": r["path"], "partition": r["partition_key"] or None, "records": records, "size": r["size"],
            "position_deletes": p, "deletion_vector_deletes": dv, "equality_delete_files": len(eqs),
            "equality_delete_rows_upper_bound": sum(e["records"] or 0 for e in eqs),
            "estimated_deleted_rows": known if not eqs else None, "known_deleted_rows": known,
            "known_deleted_fraction": round(known / records, 4) if records else None,
        })
    ranked.sort(key=lambda x: (-(x["known_deleted_rows"] or 0), -x["equality_delete_files"]))
    return {
        "snapshot_id": str(snap.snapshot_id), "total_data_files": total_files, "total_data_files_with_deletes": len(ranked), "ranked_files": ranked[:limit],
        "delete_files": {"total": len(flat), "position": sum(1 for d in flat if d["file_type"] == "position_delete"),
                         "equality": sum(1 for d in flat if d["file_type"] == "equality_delete"), "deletion_vectors": sum(1 for d in flat if d["file_type"] == "deletion_vector")},
        "position_delete_files_scanned": scanned_files, "unattributed_position_delete_rows": unscanned_rows,
        "notes": ["Deleted-row counts for deletion vectors and position deletes are exact (metadata cardinality / file_path column); duplicates across delete files are not de-duplicated.",
                  "Equality deletes cannot be converted to a row count without scanning data; the applicable file count and an upper bound on delete rows are shown instead."],
    }


def filter_for(**kw: Any) -> FileFilter:
    return FileFilter(**kw)
