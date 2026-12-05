"""Delta Lake exploration, comparison, diagnostics-adjacent and what-if planner endpoints.

Table overview, freshness, refresh, version picker and diagnostics jobs are shared with the other formats (see ``tables`` and ``analysis``).
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from otflens.api.deps import Page, envelope, get_db, page_params, perm
from otflens.db.models import User
from otflens.domain.models import TableFormat
from otflens.errors import UnsupportedFeature, ValidationFailed
from otflens.readers.parquet import ParquetReader
from otflens.services import delta as delta_service
from otflens.services import delta_planners, delta_sql, resolver

router = APIRouter(prefix="/api/v1/delta/{table_ref}", tags=["delta"])
_parquet = ParquetReader()


def delta_dep(table_ref: str, db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    ct = resolver.load_table(db, user, table_ref)
    if ct.handle.format != TableFormat.DELTA:
        raise UnsupportedFeature(f"The Delta explorer is not available for {ct.handle.format.value} tables",
                                 hint="Use the Metadata Explorer, Snapshots and Files pages for this table.")
    return ct


@router.get("/summary", summary="Delta table summary: protocol, features, configuration, counters, checkpoints")
def summary(table_ref: str, ct=Depends(delta_dep)):
    return delta_service.summary(ct.handle)


@router.get("/versions", summary="Commit history (newest first)")
def versions(table_ref: str, page: Page = Depends(page_params), operation: str | None = None, ct=Depends(delta_dep)):
    items, total = delta_service.list_versions(ct.handle, page.offset, page.limit, operation)
    return envelope(items, total, page)


@router.get("/versions/{version}", summary="One commit: actions, commit info, file changes, schema and configuration changes")
def version_detail(table_ref: str, version: int, file_limit: int = Query(100, ge=1, le=1000), action_limit: int = Query(100, ge=1, le=1000), ct=Depends(delta_dep)):
    return delta_service.version_detail(ct.handle, version, file_limit=file_limit, action_limit=action_limit)


@router.get("/schema", summary="Schema revisions and evolution")
def schema(table_ref: str, ct=Depends(delta_dep)):
    return delta_service.schema_view(ct.handle)


@router.get("/log", summary="Every object in _delta_log: JSON commits, checkpoints, _last_checkpoint, checksums, compacted logs and sidecars")
def log(table_ref: str, ct=Depends(delta_dep)):
    return delta_service.log_files(ct.handle, ct.storage)


@router.get("/log/file", summary="Contents of one transaction-log file (commit actions, checkpoint schema and rows, small JSON files)")
def log_file(table_ref: str, name: str, limit: int = Query(200, ge=1, le=2000), ct=Depends(delta_dep)):
    return delta_service.log_file_content(ct.handle, ct.storage, name, limit)


@router.get("/files", summary="Data files at a version (active, removed or both): filter, sort, paginate or group")
def files(table_ref: str, version: str | None = None, path: str | None = None, partition: str | None = None, min_size: int | None = None,
          max_size: int | None = None, has_deletion_vector: bool | None = None, has_stats: bool | None = None, added_in_version: int | None = None,
          sort: str = "path", desc: bool = False, group_by: str | None = Query(None, pattern="^(partition|version|deletion_vector)$"),
          with_stats: bool = False, status: str = Query("active", pattern="^(active|removed|all)$"), page: Page = Depends(page_params), ct=Depends(delta_dep)):
    return delta_service.files(ct.handle, version=version, path_contains=path, partition_contains=partition, min_size=min_size, max_size=max_size,
                               has_dv=has_deletion_vector, has_stats=has_stats, added_in_version=added_in_version, sort=sort, desc=desc,
                               offset=page.offset, limit=page.limit, group_by=group_by, with_stats=with_stats, status=status)


@router.get("/files/detail", summary="One file: statistics, partition values, deletion vector, add/remove history and storage check")
def file_detail(table_ref: str, path: str, ct=Depends(delta_dep)):
    return delta_service.file_detail(ct.handle, path, ct.storage)


@router.get("/files/parquet", summary="Parquet footer of a data file: schema, row groups, column chunks and statistics")
def parquet_footer(table_ref: str, path: str, max_row_groups: int = Query(200, ge=1, le=2000), ct=Depends(delta_dep)):
    return _parquet.inspect(ct.storage, delta_service.resolve_file_uri(ct.handle, path), max_row_groups=max_row_groups)


@router.get("/files/rows", summary="Rows of a data file as the table sees them: logical names, partition values, deletion vectors applied")
def data_rows(table_ref: str, path: str, version: str | None = None, columns: list[str] | None = Query(None), offset: int = Query(0, ge=0),
              limit: int = Query(50, ge=1, le=10_000), filters: str | None = Query(None, description='JSON object of exact matches, e.g. {"region":"EU"}'),
              include_deleted: bool = False, ct=Depends(delta_dep)):
    flt: dict[str, Any] | None = None
    if filters:
        try:
            flt = json.loads(filters)
        except json.JSONDecodeError as exc:
            raise ValidationFailed("filters must be a JSON object") from exc
        if not isinstance(flt, dict):
            raise ValidationFailed("filters must be a JSON object")
    return delta_service.data_rows(ct.handle, ct.storage, path, version, offset=offset, limit=limit, columns=columns, filters=flt,
                                   include_deleted=include_deleted)


@router.get("/deletion-vectors", summary="Files carrying deletion vectors")
def deletion_vectors(table_ref: str, version: str | None = None, limit: int = Query(200, ge=1, le=2000), ct=Depends(delta_dep)):
    return delta_service.deletion_vectors(ct.handle, version, limit)


@router.get("/deletion-vectors/inspect", summary="Decode and verify one deletion vector (checksum, size, cardinality)")
def inspect_deletion_vector(table_ref: str, path: str, version: str | None = None, ct=Depends(delta_dep)):
    return delta_service.inspect_deletion_vector(ct.handle, path, version)


@router.get("/deletion-vectors/bytes", summary="Bounded hexadecimal preview of a deletion vector")
def deletion_vector_bytes(table_ref: str, path: str, version: str | None = None, ct=Depends(delta_dep)):
    return delta_service.deletion_vector_bytes(ct.handle, ct.storage, path, version)


@router.get("/deletion-vectors/rows", summary="Bounded preview of deleted Parquet row values")
def deletion_vector_rows(table_ref: str, path: str, version: str | None = None, ct=Depends(delta_dep)):
    return delta_service.deletion_vector_rows(ct.handle, ct.storage, path, version)


@router.get("/compare", summary="Compare two versions: files, deletion vectors, schema, configuration and protocol")
def compare(table_ref: str, from_version: str, to_version: str, limit: int = Query(200, ge=1, le=5000), ct=Depends(delta_dep)):
    return delta_service.compare(ct.handle, from_version, to_version, limit)


@router.get("/analytics", summary="File size distribution, partitions, deletion vectors, growth and commit activity")
def analytics(table_ref: str, version: str | None = None, ct=Depends(delta_dep)):
    return delta_service.analytics(ct.handle, version)


@router.get("/storage", summary="Compare the object listing with the log: missing, unreferenced and removed-but-present files")
def storage(table_ref: str, max_objects: int = Query(1_000_000, ge=1000, le=5_000_000), grace_hours: float = Query(72, ge=0, le=8760),
            _: User = Depends(perm("jobs:run")), ct=Depends(delta_dep)):
    return delta_service.storage_comparison(ct.handle, ct.storage, max_objects=max_objects, grace_hours=grace_hours)


@router.get("/sql", summary="Spark, Trino and Teradata SQL templates (not executed)")
def sql(table_ref: str, engine: str = "spark", version: str | None = None,
        datalake: str | None = Query(None, min_length=1, max_length=128), ct=Depends(delta_dep)):
    return delta_sql.generate(ct.handle, engine, version, datalake=datalake)


# ----------------------------------------------------------------------------- planners
class Predicate(BaseModel):
    column: str
    op: str
    value: Any = None


class ScanIn(BaseModel):
    predicates: list[Predicate] = Field(default_factory=list)
    version: str | None = None


@router.post("/planners/scan", summary="Scan planning simulator: partition and statistics pruning (estimate)")
def plan_scan(table_ref: str, body: ScanIn, _: User = Depends(perm("planners:run")), ct=Depends(delta_dep)):
    return delta_planners.plan_scan(ct.handle, [p.model_dump() for p in body.predicates], body.version)


class CompactionIn(BaseModel):
    version: str | None = None
    target_bytes: int | None = Field(None, gt=0)
    min_file_bytes: int | None = Field(None, gt=0)
    min_input_files: int = Field(2, ge=2)
    dv_rewrite_ratio: float = Field(delta_planners.DV_REWRITE_RATIO, ge=0, le=1)


@router.post("/planners/compaction", summary="OPTIMIZE what-if: small-file bin packing per partition (never rewrites anything)")
def plan_compaction(table_ref: str, body: CompactionIn, _: User = Depends(perm("planners:run")), ct=Depends(delta_dep)):
    return delta_planners.plan_compaction(ct.handle, version=body.version, target_bytes=body.target_bytes, min_file_bytes=body.min_file_bytes,
                                          min_input_files=body.min_input_files, dv_rewrite_ratio=body.dv_rewrite_ratio)


class VacuumIn(BaseModel):
    retention_hours: float | None = Field(None, ge=0, le=87_600)
    use_listing: bool = True


@router.post("/planners/vacuum", summary="VACUUM what-if: files that would be deleted and the time travel it would end (never deletes anything)")
def plan_vacuum(table_ref: str, body: VacuumIn, _: User = Depends(perm("planners:run")), ct=Depends(delta_dep)):
    return delta_planners.plan_vacuum(ct.handle, ct.storage, retention_hours=body.retention_hours, use_listing=body.use_listing)


class DeleteImpactIn(BaseModel):
    predicates: list[Predicate] = Field(default_factory=list)
    version: str | None = None


@router.post("/planners/delete-impact", summary="DELETE what-if: files dropped, rewritten or marked with deletion vectors (estimate)")
def delete_impact(table_ref: str, body: DeleteImpactIn, _: User = Depends(perm("planners:run")), ct=Depends(delta_dep)):
    return delta_planners.analyze_delete_impact(ct.handle, [p.model_dump() for p in body.predicates], body.version)
