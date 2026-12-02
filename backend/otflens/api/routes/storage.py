from __future__ import annotations

import json
import mimetypes
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from otflens.api.deps import audit, get_db, perm
from otflens.api.routes.tables import ct_dep
from otflens.db.models import User
from otflens.errors import NotFound, ValidationFailed
from otflens.plugins.base import get_registry
from otflens.readers.delete_files import (
    inspect_deletion_vector,
    inspect_equality_deletes,
    inspect_position_deletes,
)
from otflens.readers.parquet import ParquetReader
from otflens.readers.puffin import PuffinReader
from otflens.services import jobs, storage_tree
from otflens.storage.paths import basename

router = APIRouter(prefix="/api/v1/tables/{table_ref}", tags=["storage & files"])


@router.post("/storage/scan", summary="Build the storage comparison (listing + metadata) as a background job")
def storage_scan(table_ref: str, max_objects: int = Query(2_000_000, ge=1000), user: User = Depends(perm("jobs:run")), ct=Depends(ct_dep)):
    return {"job_id": jobs.submit("storage_scan", {"table_ref": table_ref, "max_objects": max_objects}, user.username)}


def _ready(ct, build: str | None) -> bool:
    if storage_tree.storage_ready(ct.handle):
        return True
    if build == "sync":
        storage_tree.ensure_paths(ct.handle, ct.storage)
        return True
    if build == "metadata":
        storage_tree.build_paths(ct.handle, ct.storage, list_storage=False)
        return True
    return False


@router.get("/storage/summary", summary="Classification totals (live, historical, orphan, missing, outside location, ...)")
def storage_summary(table_ref: str, build: str | None = Query(None, pattern="^(sync|metadata)$"), ct=Depends(ct_dep)):
    if not _ready(ct, build):
        return {"ready": False, "hint": "Start POST /storage/scan, or pass build=sync (small tables) / build=metadata (no storage listing)."}
    return {"ready": True, **storage_tree.summary(ct.handle)}


@router.get("/storage/children", summary="Folder children for the tree views (metadata | storage | compare modes), paginated")
def storage_children(table_ref: str, mode: str = Query("compare", pattern="^(metadata|storage|compare)$"), directory: str | None = None, role: str | None = None,
                     kind: str | None = None, q: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=1000),
                     build: str | None = Query(None, pattern="^(sync|metadata)$"), ct=Depends(ct_dep)):
    if not _ready(ct, build):
        return {"ready": False, "nodes": [], "total": 0}
    if directory:
        ct.storage.authorize(directory)
    return {"ready": True, **storage_tree.list_children(ct.handle, mode=mode, directory=directory, role=role, kind=kind, q=q, offset=offset, limit=limit)}


@router.get("/storage/treemap", summary="Hierarchical size data for treemap / sunburst views")
def storage_treemap(table_ref: str, depth: int = Query(3, ge=1, le=6), mode: str = Query("compare", pattern="^(metadata|storage|compare)$"), role: str | None = None,
                    build: str | None = Query(None, pattern="^(sync|metadata)$"), ct=Depends(ct_dep)):
    if not _ready(ct, build):
        return {"ready": False}
    return {"ready": True, "root": storage_tree.treemap(ct.handle, depth=depth, mode=mode, role=role)}


@router.get("/storage/partitions", summary="Partition-grouped view (files grouped by partition values, independent of directory layout)")
def storage_partitions(table_ref: str, snapshot_id: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=1000), ct=Depends(ct_dep)):
    snap = ct.handle.resolve_snapshot(snapshot_id)
    return storage_tree.partition_groups(ct.handle, snap.snapshot_id if snap else None, offset, limit)


@router.get("/storage/outside", summary="Metadata-referenced files outside the table location")
def storage_outside(table_ref: str, build: str | None = Query(None, pattern="^(sync|metadata)$"), ct=Depends(ct_dep)):
    if not _ready(ct, build):
        return {"ready": False, "items": []}
    return {"ready": True, "items": storage_tree.authorised_outside(ct.handle, ct.storage)}


@router.get("/storage/path", summary="Cross-link: everything known about one path (manifest entries and physical object)")
def storage_path(table_ref: str, path: str, ct=Depends(ct_dep)):
    h = ct.handle
    idx = h.ensure_index()
    hist = idx.file_history(path)
    phys = None
    try:
        info = ct.storage.stat(path)
        phys = {"exists": info is not None, "size": info.size if info else None, "mtime_ms": info.mtime_ms if info else None}
    except Exception as exc:  # noqa: BLE001
        phys = {"exists": None, "error": getattr(exc, "message", type(exc).__name__)}
    row = idx.rows("SELECT role, kind FROM paths WHERE path = ?", [path]) if storage_tree.storage_ready(h) else []
    return {"path": path, "classification": row[0] if row else None, "manifest_entries": len(hist), "physical": phys,
            "type_guess": h.classify_path(path).value}


# ----------------------------------------------------------------------------- readers
_parquet, _puffin = ParquetReader(), PuffinReader()


@router.get("/files/parquet", summary="Parquet footer: schema, row groups, column chunks, encodings, codecs, statistics, page index")
def parquet_inspect(table_ref: str, path: str, max_row_groups: int = Query(200, ge=1, le=2000), ct=Depends(ct_dep)):
    return _parquet.inspect(ct.storage, path, max_row_groups=max_row_groups)


@router.get("/files/parquet/rows", summary="Bounded row preview with column selection, exact-value filters, counting and row ranges")
def parquet_rows(table_ref: str, path: str, columns: list[str] | None = Query(None), offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=10_000),
                 filters: str | None = Query(None, description='JSON object of exact matches, e.g. {"region":"EU"}'), count: bool = False, ct=Depends(ct_dep)):
    flt: dict[str, Any] | None = None
    if filters:
        try:
            flt = json.loads(filters)
        except json.JSONDecodeError as exc:
            raise ValidationFailed("filters must be a JSON object") from exc
        if not isinstance(flt, dict):
            raise ValidationFailed("filters must be a JSON object")
    return _parquet.sample(ct.storage, path, columns=columns, offset=offset, limit=limit, filters=flt, count_matches=count)


@router.get("/files/puffin", summary="Puffin header, footer, blobs, offsets, sizes and properties")
def puffin_inspect(table_ref: str, path: str, ct=Depends(ct_dep)):
    return _puffin.inspect(ct.storage, path)


@router.get("/files/delete", summary="Inspect a delete file (position, equality or deletion vector)")
def delete_inspect(table_ref: str, path: str, ct=Depends(ct_dep), offset: int | None = None, length: int | None = None, referenced: str | None = None):
    h = ct.handle
    rows = h.ensure_index().file_history(path)
    if not rows:
        raise NotFound("Path is not a delete file referenced by the table")
    ftype = rows[-1]["file_type"]
    if ftype == "position_delete":
        return inspect_position_deletes(ct.storage, path)
    if ftype == "equality_delete":
        import json as _j

        return inspect_equality_deletes(ct.storage, path, equality_ids=_j.loads(rows[-1]["eq_ids"]) if rows[-1]["eq_ids"] else [])
    if ftype == "deletion_vector":
        r = rows[-1]
        data_rows = None
        if r["ref_file"]:
            ref = h.ensure_index().rows("SELECT MAX(records) r FROM entries WHERE path = ?", [r["ref_file"]])
            data_rows = ref[0]["r"] if ref else None
        return inspect_deletion_vector(ct.storage, path, offset if offset is not None else r["dv_offset"], length if length is not None else r["dv_size"],
                                       referenced_data_file=referenced or r["ref_file"], data_file_records=data_rows)
    raise ValidationFailed(f"{path} is a {ftype} file, not a delete file")


@router.get("/files/inspect", summary="Auto-select a reader plugin by file type")
def auto_inspect(table_ref: str, path: str, ct=Depends(ct_dep)):
    reader = get_registry().reader_for(path)
    if reader is None:
        raise ValidationFailed(f"No file reader plugin handles '{basename(path)}'", hint="Supported: Parquet, Puffin. ORC is an extension point.")
    return {"reader": reader.name, **reader.inspect(ct.storage, path)}


@router.get("/files/download", summary="Download an authorised file exactly as stored (size limited)")
def download(table_ref: str, path: str, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("downloads:files")), ct=Depends(ct_dep)):
    info = ct.storage.stat(path)
    if info is None:
        raise NotFound("Object does not exist")
    gen = ct.storage.stream(path)  # enforces the size limit before streaming
    audit(db, request, user, "file.download", target_type="file", target=path, details={"size": info.size, "table_ref": table_ref})
    db.commit()
    media = mimetypes.guess_type(path)[0] or "application/octet-stream"
    name = basename(path).replace('"', "")
    return StreamingResponse(gen, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"', "Content-Length": str(info.size)})
