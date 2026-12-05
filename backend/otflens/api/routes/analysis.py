from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from otflens.api.deps import audit, get_db, perm
from otflens.api.routes.tables import any_table_dep, ct_dep
from otflens.db.models import DiagnosticRun, RetentionRuleSet, User
from otflens.domain.models import ConnectionProfile, TableFormat
from otflens.errors import NotFound, ValidationFailed
from otflens.services import analytics, diff, jobs, planners, resolver, sqlgen, teradata
from otflens.services.analysis import snapshot_aggregates
from otflens.services.connections import get_connection, to_profile
from otflens.services.job_handlers import diagnostics_for

router = APIRouter(prefix="/api/v1/tables/{table_ref}", tags=["analysis"])
global_router = APIRouter(prefix="/api/v1", tags=["analysis"])


# ----------------------------------------------------------------------------- diagnostics
class DiagIn(BaseModel):
    snapshot_id: str | None = None
    include_storage: bool = True
    background: bool = True


@router.post("/diagnostics", summary="Run diagnostics (background job by default; synchronous when background=false)")
def run_diag(table_ref: str, body: DiagIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("jobs:run"))):
    resolver.load_table(db, user, table_ref)  # surfaces access and open errors before a job is queued
    if body.background:
        job_id = jobs.submit("diagnostics", {"table_ref": table_ref, "snapshot_id": body.snapshot_id, "include_storage": body.include_storage}, user.username)
        return {"job_id": job_id}
    out = diagnostics_for(db, user, table_ref, snapshot_id=body.snapshot_id, include_storage=body.include_storage)
    audit(db, request, user, "diagnostics.run", target_type="table", target=table_ref)
    return out


@router.get("/diagnostics/latest", summary="Most recent persisted diagnostic run")
def latest_diag(table_ref: str, db: Session = Depends(get_db), user: User = Depends(perm("tables:read")), ct=Depends(any_table_dep)):
    row = db.scalar(select(DiagnosticRun).where(DiagnosticRun.table_ref == table_ref).order_by(DiagnosticRun.created_at.desc()).limit(1))
    if row is None:
        raise NotFound("No diagnostics have been run for this table yet", hint="POST /diagnostics first.")
    current = ct.handle.table().metadata_location if ct.handle.format == TableFormat.DELTA else ct.handle.md.metadata_location
    return {**row.report, "run_id": row.id, "created_at": row.created_at.isoformat(),
            "stale": row.metadata_location != current}


@router.get("/diagnostics/history", summary="Health score trend across persisted runs")
def diag_history(table_ref: str, limit: int = Query(50, le=500), db: Session = Depends(get_db), _: User = Depends(perm("tables:read"))):
    rows = db.scalars(select(DiagnosticRun).where(DiagnosticRun.table_ref == table_ref).order_by(DiagnosticRun.created_at.desc()).limit(limit)).all()
    return {"items": [{"run_id": r.id, "created_at": r.created_at.isoformat(), "overall": r.overall, "snapshot_id": r.snapshot_id,
                       "dimensions": {k: v["score"] for k, v in r.report["health"]["dimensions"].items()},
                       "failed": sum(1 for f in r.report["findings"] if f["status"] == "fail")} for r in rows]}


# ----------------------------------------------------------------------------- analytics
@router.get("/analytics/files", summary="Size histogram, small/target/oversized split, partition heatmap data")
def an_files(table_ref: str, snapshot_id: str | None = None, date_from_ms: int | None = None, date_to_ms: int | None = None, partition: str | None = None,
             file_format: str | None = None, content_type: str | None = None, db: Session = Depends(get_db), ct=Depends(ct_dep)):
    return analytics.file_analytics(ct.handle, snapshot_id=snapshot_id, date_from_ms=date_from_ms, date_to_ms=date_to_ms, partition=partition,
                                    file_format=file_format, content_type=content_type, thresholds=resolver.thresholds(db))


@router.get("/analytics/growth", summary="Records / bytes / files over snapshots (from snapshot summaries)")
def an_growth(table_ref: str, ct=Depends(ct_dep)):
    return analytics.growth(ct.handle)


@router.get("/analytics/commits", summary="Commit activity, operations, writers and snapshot timeline")
def an_commits(table_ref: str, unit: str = Query("day", pattern="^(day|hour)$"), date_from_ms: int | None = None, date_to_ms: int | None = None, ct=Depends(ct_dep)):
    return analytics.commit_activity(ct.handle, unit=unit, date_from_ms=date_from_ms, date_to_ms=date_to_ms)


@router.get("/analytics/summary", summary="Aggregated evidence used by diagnostics (current or chosen snapshot)")
def an_summary(table_ref: str, snapshot_id: str | None = None, db: Session = Depends(get_db), ct=Depends(ct_dep)):
    snap = ct.handle.resolve_snapshot(snapshot_id)
    return snapshot_aggregates(ct.handle, snap.snapshot_id if snap else None, resolver.thresholds(db))


# ----------------------------------------------------------------------------- planners
class Predicate(BaseModel):
    column: str
    op: str
    value: Any = None


class ScanIn(BaseModel):
    predicates: list[Predicate] = Field(default_factory=list)
    snapshot_id: str | None = None


@router.post("/planners/scan", summary="Scan planning simulator (estimates; clearly not query-engine execution)")
def plan_scan(table_ref: str, body: ScanIn, _: User = Depends(perm("planners:run")), ct=Depends(ct_dep)):
    return planners.plan_scan(ct.handle, [p.model_dump() for p in body.predicates], snapshot_id=body.snapshot_id)


class RetentionIn(BaseModel):
    min_snapshots_to_keep: int | None = Field(None, ge=1)
    max_snapshot_age_ms: int | None = Field(None, ge=0)
    max_age_days: float | None = Field(None, ge=0)
    keep_last_n: int | None = Field(None, ge=1)
    keep_days: float | None = Field(None, ge=0)
    default_max_ref_age_ms: int | None = Field(None, ge=0)
    refs: dict[str, dict[str, int]] = Field(default_factory=dict)


@router.post("/planners/retention", summary="Snapshot retention what-if (never expires anything)")
def plan_retention(table_ref: str, body: RetentionIn, _: User = Depends(perm("planners:run")), ct=Depends(ct_dep)):
    return planners.plan_retention(ct.handle, body.model_dump(exclude_none=True))


class RuleSetIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    rules: RetentionIn


@router.get("/planners/retention/rule-sets", summary="Saved retention rule sets")
def list_rule_sets(table_ref: str, db: Session = Depends(get_db), user: User = Depends(perm("planners:run"))):
    rows = db.scalars(select(RetentionRuleSet).where(RetentionRuleSet.owner_id == user.id)).all()
    return {"items": [{"id": r.id, "name": r.name, "rules": r.rules, "table_ref": r.table_ref} for r in rows if r.table_ref in (None, table_ref)]}


@router.post("/planners/retention/rule-sets", status_code=201, summary="Save a rule set")
def save_rule_set(table_ref: str, body: RuleSetIn, db: Session = Depends(get_db), user: User = Depends(perm("planners:run"))):
    row = RetentionRuleSet(name=body.name, owner_id=user.id, table_ref=table_ref, rules=body.rules.model_dump(exclude_none=True))
    db.add(row)
    db.flush()
    return {"id": row.id, "name": row.name, "rules": row.rules}


@router.post("/planners/retention/compare", summary="Compare two saved rule sets (or inline rules) on this table")
def compare_rule_sets(table_ref: str, a: int, b: int, db: Session = Depends(get_db), user: User = Depends(perm("planners:run")), ct=Depends(ct_dep)):
    ra, rb = db.get(RetentionRuleSet, a), db.get(RetentionRuleSet, b)
    if not ra or not rb or ra.owner_id != user.id or rb.owner_id != user.id:
        raise NotFound("Rule set not found")
    pa, pb = planners.plan_retention(ct.handle, ra.rules), planners.plan_retention(ct.handle, rb.rules)
    return {"a": {"name": ra.name, "plan": pa}, "b": {"name": rb.name, "plan": pb}, "comparison": planners.compare_retention_plans(pa, pb)}


class CompactionIn(BaseModel):
    target_bytes: int | None = Field(None, gt=0)
    min_input_files: int = Field(5, ge=1)
    min_file_ratio: float = Field(0.75, gt=0, le=1)
    max_file_ratio: float = Field(1.8, ge=1)
    delete_file_threshold: int = Field(2, ge=1)
    snapshot_id: str | None = None


@router.post("/planners/compaction", summary="Compaction what-if (never rewrites data)")
def plan_compaction(table_ref: str, body: CompactionIn, _: User = Depends(perm("planners:run")), ct=Depends(ct_dep)):
    return planners.plan_compaction(ct.handle, **body.model_dump())


@router.get("/planners/delete-impact", summary="Rank data files by applicable deletes")
def delete_impact(table_ref: str, snapshot_id: str | None = None, limit: int = Query(100, le=1000), _: User = Depends(perm("planners:run")), ct=Depends(ct_dep)):
    return planners.analyze_delete_impact(ct.handle, ct.storage, snapshot_id=snapshot_id, limit=limit)


# ----------------------------------------------------------------------------- diffs
@router.get("/diff/snapshots", summary="Compare two snapshots")
def diff_snapshots(table_ref: str, from_id: str, to_id: str, limit: int = Query(500, le=5000), ct=Depends(ct_dep)):
    return diff.snapshot_diff(ct.handle, from_id, to_id, limit=limit).model_dump(mode="json")


@router.get("/diff/metadata", summary="Compare any two metadata.json versions of the table")
def diff_metadata(table_ref: str, from_location: str, to_location: str, ct=Depends(ct_dep)):
    return diff.diff_metadata_files(ct.storage, from_location, to_location)


@global_router.post("/compare/tables", summary="Compare 2-5 tables (possibly from different catalogs)")
def compare_tables(body: dict[str, Any], db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    refs = body.get("table_refs") or []
    if not isinstance(refs, list) or not 2 <= len(refs) <= 5:
        raise ValidationFailed("Provide between 2 and 5 table_refs")
    handles = {}
    for i, r in enumerate(refs):
        ct = resolver.load_table(db, user, r)
        handles[f"{chr(65 + i)}: {ct.handle.table().ident}"] = ct.handle
    return diff.compare_tables(handles, resolver.thresholds(db))


# ----------------------------------------------------------------------------- teradata, SQL, DDL
@global_router.get("/teradata/releases", tags=["teradata"], summary="Configured Teradata releases, features and the rule source")
def td_releases(_: User = Depends(perm("tables:read"))):
    return teradata.release_catalog()


@router.get("/teradata/compatibility", tags=["teradata"], summary="Compatibility matrix for this table (versioned rules; unknown is never guessed)")
def td_compat(table_ref: str, release: list[str] | None = Query(None), ct=Depends(ct_dep)):
    return teradata.evaluate(ct.handle.capabilities(), release)


@router.get("/teradata/insights", tags=["teradata"], summary="Evidence-based Teradata-focused insights")
def td_insights(table_ref: str, release: list[str] | None = Query(None), db: Session = Depends(get_db), ct=Depends(ct_dep)):
    compat = teradata.evaluate(ct.handle.capabilities(), release)
    snap = ct.handle.md.current_snapshot_id
    agg = snapshot_aggregates(ct.handle, snap, resolver.thresholds(db)) if snap is not None else None
    return {"compatibility_summary": [{"release": r["release"], "verdict": r["verdict"], "counts": r["counts"]} for r in compat["releases"]],
            "insights": teradata.insights(ct.handle, agg, compat)}


@global_router.get("/sql/engines", tags=["sql"], summary="SQL generator profiles")
def sql_engines(_: User = Depends(perm("tables:read"))):
    return sqlgen.engines()


@router.get("/sql", tags=["sql"], summary="Generate SQL for Spark / Trino / Teradata from this table's actual metadata")
def gen_sql(table_ref: str, engine: str, snapshot_id: str | None = None, catalog: str = "iceberg", feature: list[str] | None = Query(None), ct=Depends(ct_dep)):
    h = ct.handle
    return sqlgen.generate(h.table(), h.list_versions(), engine, snapshot_id=snapshot_id, catalog=catalog, features=feature)


class DdlIn(BaseModel):
    connection_id: int
    release: str = "default"
    datalake_name: str | None = None
    authorization_name: str | None = None
    catalog_authorization_name: str | None = None


@global_router.post("/teradata/ddl", tags=["teradata"], summary="Generate (never execute) Teradata CREATE AUTHORIZATION / CREATE DATALAKE from a saved connection")
def gen_ddl(body: DdlIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    row = get_connection(db, user, body.connection_id)
    p: ConnectionProfile = to_profile(row)
    out = sqlgen.generate_ddl(p, release=body.release, datalake_name=body.datalake_name, authorization_name=body.authorization_name,
                              catalog_authorization_name=body.catalog_authorization_name)
    audit(db, request, user, "ddl.generate", target_type="connection", target=str(body.connection_id))
    return out
