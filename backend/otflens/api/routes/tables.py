from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from otflens.api.deps import Page, audit, envelope, get_db, page_params, perm
from otflens.db.models import User
from otflens.domain.models import TableFormat
from otflens.errors import NotFound, ValidationFailed
from otflens.formats.iceberg.index import FileFilter, row_to_fileref
from otflens.formats.iceberg.types import comparable
from otflens.services import jobs, resolver, table_service
from otflens.services.delta import list_versions as delta_list_versions
from otflens.services.delta import overview_payload as delta_overview
from otflens.services.diff import side_by_side

router = APIRouter(prefix="/api/v1/tables/{table_ref}", tags=["tables"])


def ct_dep(table_ref: str, db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    """Table for Iceberg-only routes (manifests, snapshots, Iceberg planners). Other formats get a clear 422 instead of a crash."""
    ct = resolver.load_table(db, user, table_ref)
    table_service.require_iceberg(ct.handle, "This view")
    return ct


def any_table_dep(table_ref: str, db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    """Table of any supported format, for the few routes that are format-aware."""
    return resolver.load_table(db, user, table_ref)


def _snap(handle, snapshot_id: str | None):
    s = handle.resolve_snapshot(snapshot_id)
    return s


@router.get("", summary="Table overview")
def overview(table_ref: str, ct=Depends(any_table_dep)):
    if ct.handle.format == TableFormat.DELTA:
        return delta_overview(table_ref, ct.handle)
    h = ct.handle
    md = h.md
    t = h.table()
    cur = md.current_snapshot
    manifests = h.manifests(cur.snapshot_id) if cur else []
    delete_manifests = [m for m in manifests if m.content == 1]
    summary_int = (lambda k: cur.summary_int(k)) if cur else (lambda k: None)  # noqa: E731
    data_files = summary_int("total-data-files")
    if data_files is None and manifests:
        data_files = sum((m.added_files_count or 0) + (m.existing_files_count or 0) for m in manifests if m.content == 0)
    delete_files = summary_int("total-delete-files")
    if delete_files is None and delete_manifests:
        delete_files = sum((m.added_files_count or 0) + (m.existing_files_count or 0) for m in delete_manifests)
    return {
        "table_ref": table_ref, "table": t.model_dump(mode="json"),
        "counters": {
            "snapshots": len(md.snapshots), "schemas": len(md.schemas), "partition_specs": len(md.specs), "sort_orders": len(md.sort_orders), "refs": len(md.refs),
            "manifests": len(manifests), "data_manifests": len(manifests) - len(delete_manifests), "delete_manifests": len(delete_manifests),
            "data_files": data_files, "delete_files": delete_files if delete_files is not None else 0, "total_bytes": summary_int("total-files-size"),
            "total_records": summary_int("total-records"),
            "source": "snapshot summary and manifest-list counters (no manifests were read)",
        },
        "current_snapshot": None if cur is None else {"id": str(cur.snapshot_id), "timestamp_ms": cur.timestamp_ms, "operation": cur.summary.get("operation"),
                                                      "manifest_list": cur.manifest_list},
        "index_ready": h.index().is_built(),
    }


@router.get("/freshness", summary="Is a newer metadata version available?")
def get_freshness(table_ref: str, db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    conn_id, ident = table_service.parse_table_ref(table_ref)
    from otflens.services.connections import get_connection, to_profile

    row = get_connection(db, user, conn_id)
    return table_service.freshness(conn_id, to_profile(row), resolver.resolver_for(db), ident)


@router.post("/refresh", summary="Reload metadata and invalidate dependent caches")
def refresh(table_ref: str, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    conn_id, ident = table_service.parse_table_ref(table_ref)
    from otflens.services.connections import get_connection, to_profile

    row = get_connection(db, user, conn_id)
    res = table_service.refresh(conn_id, to_profile(row), resolver.resolver_for(db), ident)
    audit(db, request, user, "table.refresh", target_type="table", target=table_ref, details=res)
    return res


@router.get("/tree", summary="Logical metadata tree (lazy; one level per call)")
def tree(table_ref: str, node: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=1000), ct=Depends(ct_dep)):
    nodes = ct.handle.logical_tree(node, offset=offset, limit=limit)
    return {"node": node or "root", "offset": offset, "limit": limit, "nodes": [n.model_dump(mode="json") for n in nodes], "has_more": len(nodes) == limit}


@router.get("/raw", summary="Raw / decoded metadata backing a tree node")
def raw(table_ref: str, node: str, limit: int = Query(200, ge=1, le=5000), ct=Depends(ct_dep)):
    return ct.handle.node_raw(node, limit=limit)


@router.get("/metadata-versions", summary="Metadata log: every known metadata.json version")
def metadata_versions(table_ref: str, ct=Depends(ct_dep)):
    md = ct.handle.md
    items = [{"metadata_file": e.get("metadata-file"), "timestamp_ms": e.get("timestamp-ms"), "current": False} for e in md.metadata_log]
    items.append({"metadata_file": md.metadata_location, "timestamp_ms": md.last_updated_ms, "current": True})
    return {"items": items}


# ----------------------------------------------------------------------------- snapshots
def _version_view(h, v) -> dict[str, Any]:
    refs = [n for n, r in h.md.refs.items() if str(r.get("snapshot-id")) == v.version_id]
    d = v.model_dump(mode="json")
    d["refs"] = refs
    d["is_current"] = v.version_id == (str(h.md.current_snapshot_id) if h.md.current_snapshot_id is not None else None)
    return d


@router.get("/snapshots", summary="Snapshots (paginated, newest first); for Delta tables these are table versions")
def snapshots(table_ref: str, page: Page = Depends(page_params), operation: str | None = None, ct=Depends(any_table_dep)):
    if ct.handle.format == TableFormat.DELTA:
        items, total = delta_list_versions(ct.handle, page.offset, page.limit, operation)
        return envelope(items, total, page)
    vs = list(reversed(ct.handle.list_versions()))
    if operation:
        vs = [v for v in vs if v.operation == operation]
    return envelope([_version_view(ct.handle, v) for v in vs[page.offset: page.offset + page.limit]], len(vs), page)


@router.get("/snapshots/graph", summary="Commit graph: nodes, parent edges, branches and tags")
def snapshot_graph(table_ref: str, ct=Depends(ct_dep)):
    h = ct.handle
    vs = h.list_versions()
    ids = {v.version_id for v in vs}
    return {
        "nodes": [{"id": v.version_id, "timestamp_ms": v.timestamp_ms, "operation": v.operation, "sequence_number": v.sequence_number,
                   "is_current": v.version_id == (str(h.md.current_snapshot_id) if h.md.current_snapshot_id is not None else None),
                   "refs": [n for n, r in h.md.refs.items() if str(r.get("snapshot-id")) == v.version_id]} for v in vs],
        "edges": [{"from": v.parent_id, "to": v.version_id} for v in vs if v.parent_id in ids],
        "dangling_parents": [{"snapshot": v.version_id, "missing_parent": v.parent_id} for v in vs if v.parent_id and v.parent_id not in ids],
        "refs": [r.model_dump() for r in h.md.ref_list()],
        "snapshot_log": h.md.snapshot_log,
    }


@router.get("/snapshots/{snapshot_id}", summary="Snapshot details (selecting a snapshot drives every dependent panel)")
def snapshot_detail(table_ref: str, snapshot_id: str, ct=Depends(ct_dep)):
    h = ct.handle
    s = h.resolve_snapshot(snapshot_id)
    assert s is not None
    v = next(x for x in h.list_versions() if x.version_id == str(s.snapshot_id))
    ms = h.manifests(s.snapshot_id)
    out = _version_view(h, v)
    out.update(raw=s.raw, manifest_count=len(ms), data_manifests=sum(1 for m in ms if m.content == 0), delete_manifests=sum(1 for m in ms if m.content == 1),
               schema=next((sc.model_dump(mode="json") for sc in h.md.schemas if sc.schema_id == s.schema_id), None))
    return out


@router.get("/snapshots/{snapshot_id}/manifests", summary="Manifests of a snapshot")
def manifests(table_ref: str, snapshot_id: str, page: Page = Depends(page_params), content: str | None = None, ct=Depends(ct_dep)):
    ms = ct.handle.manifests(snapshot_id)
    if content:
        ms = [m for m in ms if m.content_name == content]
    items = [{"index": i, **m.to_dict()} for i, m in enumerate(ms)][page.offset: page.offset + page.limit]
    return envelope(items, len(ms), page)


@router.get("/snapshots/{snapshot_id}/manifests/{index}/entries", summary="Entries of one manifest (streamed, paginated)")
def manifest_entries(table_ref: str, snapshot_id: str, index: int, page: Page = Depends(page_params), ct=Depends(ct_dep)):
    import itertools

    from otflens.formats.iceberg.manifests import ManifestReader, entry_to_fileref

    h = ct.handle
    ms = h.manifests(snapshot_id)
    if not 0 <= index < len(ms):
        raise NotFound("No such manifest in this snapshot")
    m = ms[index]
    rd = ManifestReader(ct.storage, m)
    ft = h.field_types()
    items = [entry_to_fileref(e, m, field_types=ft).model_dump(mode="json")
             | {"entry_status": ["existing", "added", "deleted"][e.status], "data_sequence_number": e.sequence_number}
             for e in itertools.islice(rd.iter_entries(), page.offset, page.offset + page.limit)]
    header = rd.header
    return envelope(items, m.entry_count or 0, page, manifest=m.to_dict(),
                    header={"partition_spec_id": header.spec_id if header else None, "format_version": header.format_version if header else None,
                            "content": header.content if header else None})


# ----------------------------------------------------------------------------- files
def _filter_from(handle, *, manifest, content_type, status, path, partition, file_format, added_in, min_size, max_size, bounds_column, bounds_value) -> FileFilter:
    flt = FileFilter(manifest=manifest, file_type=content_type, status=status, path_contains=path, partition_contains=partition, file_format=file_format,
                     added_in_snapshot=added_in, min_size=min_size, max_size=max_size, live_only=not status)
    if bounds_column and bounds_value is not None:
        schema = handle.md.current_schema
        found = next(((fid, f) for fid, (p, f) in (schema.flat().items() if schema else []) if p == bounds_column), None)
        if found is None:
            raise ValidationFailed(f"Unknown column '{bounds_column}'")
        val = comparable(found[1].type, bounds_value)
        if val is None:
            raise ValidationFailed(f"'{bounds_value}' is not a valid {found[1].type} value")
        flt.bounds_field_id, flt.bounds_value = found[0], (float(val) if hasattr(val, "as_tuple") else val)
    return flt


@router.get("/files", summary="File explorer: filter, sort, paginate or group manifest entries")
def files(table_ref: str, snapshot_id: str | None = None, manifest: str | None = None, content_type: list[str] | None = Query(None),
          status: list[str] | None = Query(None), path: str | None = None, partition: str | None = None, file_format: str | None = None,
          added_in_snapshot: str | None = None, min_size: int | None = None, max_size: int | None = None, bounds_column: str | None = None,
          bounds_value: str | None = None, group_by: str | None = Query(None, pattern="^(partition|manifest|format|snapshot|content|status)$"),
          sort: str = "path", desc: bool = False, with_stats: bool = False, page: Page = Depends(page_params), ct=Depends(ct_dep)):
    h = ct.handle
    snap = _snap(h, snapshot_id)
    if snap is None:
        return envelope([], 0, page, snapshot_id=None)
    idx = h.ensure_index()
    flt = _filter_from(h, manifest=manifest, content_type=content_type, status=status, path=path, partition=partition, file_format=file_format,
                       added_in=added_in_snapshot, min_size=min_size, max_size=max_size, bounds_column=bounds_column, bounds_value=bounds_value)
    if group_by:
        groups, total = idx.group_stats(snap.snapshot_id, group_by, flt, offset=page.offset, limit=page.limit, sort=sort if sort in ("key", "files", "records", "bytes", "avg") else "key", desc=desc)
        return envelope(groups, total, page, snapshot_id=str(snap.snapshot_id), grouped_by=group_by)
    rows, total = idx.query_files(snap.snapshot_id, flt, sort=sort, desc=desc, offset=page.offset, limit=page.limit)
    return envelope([row_to_fileref(r, with_stats=with_stats).model_dump(mode="json") for r in rows], total, page, snapshot_id=str(snap.snapshot_id))


@router.get("/files/history", summary="File history: every manifest entry and snapshot that references a path")
def file_history(table_ref: str, path: str, ct=Depends(ct_dep)):
    idx = ct.handle.ensure_index()
    hist = idx.file_history(path)
    if not hist:
        raise NotFound("No manifest entry references this path")
    times = {s.snapshot_id: s.timestamp_ms for s in ct.handle.md.snapshots}
    out = []
    for r in hist:
        snaps = [int(x) for x in (r["in_snapshots"] or "").split(",") if x]
        out.append({"entry_status": ["existing", "added", "deleted"][r["status"]], "added_in_snapshot": str(r["snapshot_id"]) if r["snapshot_id"] is not None else None,
                    "manifest": r["manifest"], "sequence_number": r["seq"], "referenced_by_snapshots": [str(x) for x in sorted(snaps, key=lambda s: times.get(s, 0))]})
    return {"path": path, "entries": out, "first_snapshot": out[0]["added_in_snapshot"],
            "live_in_snapshots": sorted({s for e in out if e["entry_status"] != "deleted" for s in e["referenced_by_snapshots"]})}


@router.get("/files/lineage", summary="Investigation chain: file -> manifest entry -> manifest -> manifest list -> snapshot -> metadata file")
def file_lineage(table_ref: str, path: str, ct=Depends(ct_dep)):
    h = ct.handle
    idx = h.ensure_index()
    hist = idx.file_history(path)
    if not hist:
        raise NotFound("No manifest entry references this path")
    chain = []
    for r in hist:
        snaps = [int(x) for x in (r["in_snapshots"] or "").split(",") if x]
        for sid in snaps:
            s = h.md.snapshot(sid)
            chain.append({"file": path, "entry_status": ["existing", "added", "deleted"][r["status"]], "manifest": r["manifest"],
                          "manifest_list": s.manifest_list if s else None, "snapshot_id": str(sid), "timestamp_ms": s.timestamp_ms if s else None,
                          "operation": s.summary.get("operation") if s else None, "metadata_file": h.md.metadata_location})
    return {"path": path, "chain": chain}


@router.get("/files/entry", summary="Raw decoded manifest entry for a file")
def file_entry(table_ref: str, path: str, ct=Depends(ct_dep)):
    return ct.handle.entry_raw(path)


@router.post("/index", summary="Build the manifest index as a background job")
def build_index(table_ref: str, user: User = Depends(perm("jobs:run")), ct=Depends(ct_dep)):
    return {"job_id": jobs.submit("index_build", {"table_ref": table_ref}, user.username)}


# ----------------------------------------------------------------------------- schemas / specs / refs / statistics
@router.get("/schemas", summary="All schemas (historical metadata)")
def schemas(table_ref: str, ct=Depends(ct_dep)):
    md = ct.handle.md
    return {"current_schema_id": md.current_schema_id, "items": [s.model_dump(mode="json") for s in md.schemas]}


@router.get("/schemas/history", summary="Schema evolution timeline keyed by stable field ids")
def schema_history(table_ref: str, ct=Depends(ct_dep)):
    return {"items": [c.model_dump(mode="json") for c in ct.handle.schema_history()]}


@router.get("/schemas/compare", summary="Side-by-side comparison of two schemas")
def schema_compare(table_ref: str, left: int, right: int, ct=Depends(ct_dep)):
    md = ct.handle.md
    a, b = md.schema(left), md.schema(right)
    if a is None or b is None:
        raise NotFound("Schema id not found")
    return {"left": left, "right": right, "rows": side_by_side(a, b)}


@router.get("/partition-specs", summary="Partition specification history")
def partition_specs(table_ref: str, ct=Depends(ct_dep)):
    h = ct.handle
    md = h.md
    first_files = {r["spec_id"]: r for r in h.ensure_index().rows("SELECT spec_id, MIN(snapshot_id) first_snapshot, COUNT(DISTINCT path) files FROM entries WHERE file_type='data' GROUP BY spec_id")}
    snaps = {s.snapshot_id: s.timestamp_ms for s in md.snapshots}
    items = []
    for s in md.specs:
        f = first_files.get(s.spec_id)
        items.append({**s.model_dump(mode="json"), "default": s.spec_id == md.default_spec_id,
                      "first_used_in_snapshot": str(f["first_snapshot"]) if f and f["first_snapshot"] is not None else None,
                      "first_used_ms": snaps.get(f["first_snapshot"]) if f else None, "files_written": f["files"] if f else 0})
    return {"items": items}


@router.get("/sort-orders", summary="Sort order evolution")
def sort_orders(table_ref: str, ct=Depends(ct_dep)):
    md = ct.handle.md
    return {"default_sort_order_id": md.default_sort_order_id, "items": [o.model_dump(mode="json") for o in md.sort_orders]}


@router.get("/refs", summary="Branches and tags")
def refs(table_ref: str, ct=Depends(ct_dep)):
    return {"items": [r.model_dump(mode="json") for r in ct.handle.md.ref_list()]}


@router.get("/statistics", summary="Puffin statistics files referenced by the table")
def statistics(table_ref: str, ct=Depends(ct_dep)):
    md = ct.handle.md
    return {"statistics": md.statistics, "partition_statistics": md.partition_statistics}


_ = Page
