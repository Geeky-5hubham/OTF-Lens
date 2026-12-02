"""Snapshot diff, metadata JSON diff, schema comparison and multi-table comparison."""

from __future__ import annotations

import json
from typing import Any

from otflens.domain.models import FieldChange, FileRef, Schema, SnapshotDiff
from otflens.errors import NotFound, ValidationFailed
from otflens.formats.iceberg.index import row_to_fileref
from otflens.formats.iceberg.metadata import parse_metadata_bytes
from otflens.formats.iceberg.plugin import IcebergTableHandle, is_nested_str
from otflens.services.analysis import DEFAULT_THRESHOLDS, snapshot_aggregates

COUNTER_KEYS = {
    "added-data-files", "added-records", "added-files-size", "total-records", "total-files-size", "total-data-files", "total-delete-files",
    "total-position-deletes", "total-equality-deletes", "deleted-data-files", "deleted-records", "removed-files-size",
    "added-delete-files", "added-position-delete-files", "added-equality-delete-files", "changed-partition-count",
}


# ----------------------------------------------------------------------------- schema diff
def diff_schemas(a: Schema, b: Schema, *, version_id: str | None = None, timestamp_ms: int | None = None) -> list[FieldChange]:
    fa, fb = a.flat(), b.flat()
    common: dict[str, Any] = {"version_id": version_id, "timestamp_ms": timestamp_ms, "schema_id": b.schema_id}
    out: list[FieldChange] = []
    for fid, (path, f) in fb.items():
        if fid not in fa:
            out.append(FieldChange(field_id=fid, change="added", new_name=path, new_type=f.type, **common))
            continue
        opath, of = fa[fid]
        if opath != path:
            out.append(FieldChange(field_id=fid, change="renamed", old_name=opath, new_name=path, old_type=of.type, new_type=f.type, **common))
        if of.type != f.type and not (is_nested_str(of.type) and is_nested_str(f.type)):
            out.append(FieldChange(field_id=fid, change="retyped", old_name=opath, new_name=path, old_type=of.type, new_type=f.type, **common))
        if of.required != f.required:
            out.append(FieldChange(field_id=fid, change="required_changed", old_name=opath, new_name=path,
                                   old_type="required" if of.required else "optional", new_type="required" if f.required else "optional", **common))
    for fid, (opath, of) in fa.items():
        if fid not in fb:
            out.append(FieldChange(field_id=fid, change="dropped", old_name=opath, old_type=of.type, **common))
    return out


def side_by_side(a: Schema | None, b: Schema | None) -> list[dict[str, Any]]:
    fa = a.flat() if a else {}
    fb = b.flat() if b else {}
    rows = []
    for fid in sorted(set(fa) | set(fb)):
        left, right = fa.get(fid), fb.get(fid)
        if left and right:
            state = "same" if (left[0], left[1].type, left[1].required) == (right[0], right[1].type, right[1].required) else (
                "renamed" if left[0] != right[0] else "changed")
        else:
            state = "removed" if left else "added"
        rows.append({"field_id": fid, "state": state,
                     "left": None if not left else {"name": left[0], "type": left[1].type, "required": left[1].required},
                     "right": None if not right else {"name": right[0], "type": right[1].type, "required": right[1].required}})
    return rows


# ----------------------------------------------------------------------------- snapshot diff
def _live_where(alias: str = "e") -> str:
    return f"{alias}.status != 2"


def snapshot_diff(handle: IcebergTableHandle, from_id: str, to_id: str, *, limit: int = 500) -> SnapshotDiff:
    a, b = handle.resolve_snapshot(from_id), handle.resolve_snapshot(to_id)
    if a is None or b is None:
        raise NotFound("Both snapshots must exist")
    idx = handle.ensure_index()
    md = handle.md
    join = "JOIN manifest_snapshots ms ON ms.manifest = e.manifest AND ms.snapshot_id = ?"

    def only_in(x: int, y: int, types: str) -> tuple[list[dict[str, Any]], int]:
        cond = ("e.file_type = 'data'" if types == "data" else "e.file_type != 'data'")
        base = (f"FROM entries e {join} WHERE {_live_where()} AND {cond} AND e.path NOT IN ("
                f"SELECT e2.path FROM entries e2 JOIN manifest_snapshots ms2 ON ms2.manifest = e2.manifest AND ms2.snapshot_id = ? "
                f"WHERE e2.status != 2)")
        total = idx.scalar(f"SELECT COUNT(*) {base}", [x, y])
        rows = idx.rows(f"SELECT e.* {base} ORDER BY e.path LIMIT ?", [x, y, limit])
        return rows, total

    added, n_added = only_in(b.snapshot_id, a.snapshot_id, "data")
    removed, n_removed = only_in(a.snapshot_id, b.snapshot_id, "data")
    added_del, n_added_del = only_in(b.snapshot_id, a.snapshot_id, "delete")
    removed_del, n_removed_del = only_in(a.snapshot_id, b.snapshot_id, "delete")

    sa, sb = a.summary, b.summary
    summary_changes = {k: {"from": sa.get(k), "to": sb.get(k)} for k in sorted(set(sa) | set(sb)) if sa.get(k) != sb.get(k)}

    schema_changes: list[FieldChange] = []
    schema_a, schema_b = md.schema(a.schema_id), md.schema(b.schema_id)
    if schema_a and schema_b and schema_a.schema_id != schema_b.schema_id:
        schema_changes = diff_schemas(schema_a, schema_b, version_id=str(b.snapshot_id), timestamp_ms=b.timestamp_ms)

    specs_a = {r["spec_id"] for r in idx.rows(f"SELECT DISTINCT e.spec_id FROM entries e {join} WHERE e.status != 2", [a.snapshot_id])}
    specs_b = {r["spec_id"] for r in idx.rows(f"SELECT DISTINCT e.spec_id FROM entries e {join} WHERE e.status != 2", [b.snapshot_id])}

    refs_a = sorted(n for n, r in md.refs.items() if r.get("snapshot-id") == a.snapshot_id)
    refs_b = sorted(n for n, r in md.refs.items() if r.get("snapshot-id") == b.snapshot_id)
    ref_changes = [{"snapshot": str(a.snapshot_id), "refs": refs_a}, {"snapshot": str(b.snapshot_id), "refs": refs_b}]

    ta, tb = idx.snapshot_totals(a.snapshot_id), idx.snapshot_totals(b.snapshot_id)
    rec = lambda t: (t.get("data") or {}).get("records", 0)  # noqa: E731
    byt = lambda t: (t.get("data") or {}).get("bytes", 0)  # noqa: E731

    replaced: list[dict[str, Any]] = []
    if (sb.get("operation") in ("replace", "overwrite")) and removed and added:
        pa_: dict[Any, list[str]] = {}
        pb_: dict[Any, list[str]] = {}
        for r in removed:
            pa_.setdefault(r["partition_key"], []).append(r["path"])
        for r in added:
            pb_.setdefault(r["partition_key"], []).append(r["path"])
        for k in sorted(set(pa_) & set(pb_)):
            replaced.append({"partition": k or None, "removed_files": len(pa_[k]), "added_files": len(pb_[k]), "removed_paths": pa_[k][:20], "added_paths": pb_[k][:20]})

    to_refs = lambda rows: [row_to_fileref(r, with_stats=False) for r in rows]  # noqa: E731
    return SnapshotDiff(
        from_id=str(a.snapshot_id), to_id=str(b.snapshot_id), summary_changes=summary_changes, schema_changes=schema_changes,
        spec_changed=specs_a != specs_b, sort_order_changed=False,
        property_changes={k: v for k, v in summary_changes.items() if k not in COUNTER_KEYS},
        ref_changes=ref_changes, added_files=to_refs(added), removed_files=to_refs(removed), replaced_files=replaced,
        added_delete_files=to_refs(added_del), removed_delete_files=to_refs(removed_del), record_delta=rec(tb) - rec(ta), bytes_delta=byt(tb) - byt(ta),
        totals={
            "added_data_files": n_added, "removed_data_files": n_removed, "added_delete_files": n_added_del, "removed_delete_files": n_removed_del,
            "records_from": rec(ta), "records_to": rec(tb), "bytes_from": byt(ta), "bytes_to": byt(tb),
            "partition_specs_from": sorted(specs_a), "partition_specs_to": sorted(specs_b),
            "notes": ["Sort orders are table-level in Iceberg metadata, not per snapshot; compare metadata versions to see sort-order changes.",
                      "Record/byte totals are recomputed from manifest entries, not copied from snapshot summaries."],
        },
        truncated=n_added > limit or n_removed > limit or n_added_del > limit or n_removed_del > limit,
    )


# ----------------------------------------------------------------------------- metadata JSON diff
def _deep_diff(a: Any, b: Any, path: str, out: list[dict[str, Any]], cap: int = 2000) -> None:
    if len(out) >= cap:
        return
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            p = f"{path}.{k}" if path else str(k)
            if k not in a:
                out.append({"path": p, "change": "added", "new": b[k]})
            elif k not in b:
                out.append({"path": p, "change": "removed", "old": a[k]})
            else:
                _deep_diff(a[k], b[k], p, out, cap)
    elif isinstance(a, list) and isinstance(b, list):
        if all(isinstance(x, dict) and ("snapshot-id" in x or "schema-id" in x or "spec-id" in x or "order-id" in x) for x in [*a, *b]) and (a or b):
            key = next(k for k in ("snapshot-id", "schema-id", "spec-id", "order-id") if (a or b)[0].get(k) is not None or k in (a or b)[0])
            da, db = {x.get(key): x for x in a}, {x.get(key): x for x in b}
            for k in sorted(set(da) | set(db), key=str):
                p = f"{path}[{key}={k}]"
                if k not in da:
                    out.append({"path": p, "change": "added", "new": db[k]})
                elif k not in db:
                    out.append({"path": p, "change": "removed", "old": da[k]})
                else:
                    _deep_diff(da[k], db[k], p, out, cap)
        else:
            for i in range(max(len(a), len(b))):
                p = f"{path}[{i}]"
                if i >= len(a):
                    out.append({"path": p, "change": "added", "new": b[i]})
                elif i >= len(b):
                    out.append({"path": p, "change": "removed", "old": a[i]})
                else:
                    _deep_diff(a[i], b[i], p, out, cap)
    elif a != b:
        out.append({"path": path, "change": "changed", "old": a, "new": b})


def diff_metadata_files(storage, location_a: str, location_b: str) -> dict[str, Any]:
    mda = parse_metadata_bytes(storage.read_all(location_a), location_a)
    mdb = parse_metadata_bytes(storage.read_all(location_b), location_b)
    changes: list[dict[str, Any]] = []
    _deep_diff(mda.raw, mdb.raw, "", changes)
    sa, sb = {s.snapshot_id for s in mda.snapshots}, {s.snapshot_id for s in mdb.snapshots}
    schema_changes: list[FieldChange] = []
    ca, cb = mda.current_schema, mdb.current_schema
    if ca and cb:
        schema_changes = diff_schemas(ca, cb)
    props = {k: {"from": mda.properties.get(k), "to": mdb.properties.get(k)} for k in sorted(set(mda.properties) | set(mdb.properties))
             if mda.properties.get(k) != mdb.properties.get(k)}
    return {
        "from": location_a, "to": location_b, "changes": changes, "change_count": len(changes), "truncated": len(changes) >= 2000,
        "schema_changes": [c.model_dump() for c in schema_changes], "property_changes": props,
        "snapshots_added": sorted(str(x) for x in sb - sa), "snapshots_removed": sorted(str(x) for x in sa - sb),
        "format_version": {"from": mda.format_version, "to": mdb.format_version},
        "current_snapshot": {"from": mda.current_snapshot_id, "to": mdb.current_snapshot_id},
    }


# ----------------------------------------------------------------------------- table comparison
def _column_bounds(handle: IcebergTableHandle, snapshot_id: int | None) -> dict[str, dict[str, Any]]:
    idx = handle.ensure_index()
    types = handle.field_types()
    rows = idx.rows(
        "SELECT json_extract(j.value,'$.field_id') AS fid, MIN(json_extract(j.value,'$.lower_bound')) AS lo, "
        "MAX(json_extract(j.value,'$.upper_bound')) AS hi, SUM(COALESCE(json_extract(j.value,'$.null_count'),0)) AS nulls, "
        "SUM(COALESCE(json_extract(j.value,'$.value_count'),0)) AS vals "
        "FROM entries e JOIN manifest_snapshots ms ON ms.manifest = e.manifest AND ms.snapshot_id = ?, json_each(e.stats_json) j "
        "WHERE e.status != 2 AND e.file_type = 'data' AND e.stats_json IS NOT NULL GROUP BY fid", [snapshot_id])
    out = {}
    for r in rows:
        name, typ = types.get(r["fid"], (str(r["fid"]), ""))
        out[name] = {"field_id": r["fid"], "type": typ, "min": r["lo"], "max": r["hi"], "null_count": r["nulls"], "value_count": r["vals"]}
    return out


def compare_tables(handles: dict[str, IcebergTableHandle], thresholds: dict[str, Any] | None = None) -> dict[str, Any]:
    if not 2 <= len(handles) <= 5:
        raise ValidationFailed("Compare between 2 and 5 tables")
    th = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    tables: dict[str, Any] = {}
    all_cols: dict[str, dict[str, str]] = {}
    prop_keys: set[str] = set()
    for label, h in handles.items():
        t = h.table()
        cur = h.md.current_snapshot_id
        agg = snapshot_aggregates(h, cur, th) if cur is not None else None
        schema = h.md.current_schema
        cols = {path: f.type for _, (path, f) in (schema.flat().items() if schema else [])}
        for c, ty in cols.items():
            all_cols.setdefault(c, {})[label] = ty
        prop_keys |= set(t.properties)
        cs = h.md.current_spec
        so = next((s for s in h.md.sort_orders if s.order_id == h.md.default_sort_order_id), None)
        tables[label] = {
            "ident": t.ident, "format_version": t.format_version, "location": t.location, "snapshots": t.version_count,
            "properties": t.properties,
            "partition_spec": [f"{f.transform}({f.name})" for f in cs.fields] if cs else [],
            "sort_order": [f"{f.transform}(col {f.source_id}) {f.direction}" for f in so.fields] if so else [],
            "total_records": agg["data"]["records"] if agg else 0, "total_bytes": agg["data"]["bytes"] if agg else 0,
            "data_files": agg["data"]["files"] if agg else 0,
            "avg_file_bytes": agg["data"]["avg_size"] if agg else 0,
            "size_histogram": agg["size_histogram"] if agg else [],
            "files_per_partition": {"partitions": len(agg["partitions"]), "max": max([p["files"] for p in agg["partitions"]] or [0]),
                                    "avg": (sum(p["files"] for p in agg["partitions"]) / len(agg["partitions"])) if agg and agg["partitions"] else 0} if agg else None,
            "column_bounds": _column_bounds(h, cur) if cur is not None else {},
        }
    labels = list(handles)
    schema_rows = [{"column": c, "types": {lb: all_cols[c].get(lb) for lb in labels}, "identical": len({v for v in all_cols[c].values()}) == 1 and len(all_cols[c]) == len(labels)}
                   for c in sorted(all_cols)]
    prop_rows = [{"key": k, "values": {lb: tables[lb]["properties"].get(k) for lb in labels},
                  "identical": len({tables[lb]["properties"].get(k) for lb in labels}) == 1} for k in sorted(prop_keys)]
    return {"labels": labels, "tables": tables, "schema": schema_rows, "properties": prop_rows}


def to_json(obj: Any) -> str:
    return json.dumps(obj, default=str)


__all__ = ["snapshot_diff", "diff_metadata_files", "compare_tables", "diff_schemas", "side_by_side", "FileRef"]
