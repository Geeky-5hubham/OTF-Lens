from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from otflens.api.deps import Page, audit, current_user, envelope, get_db, page_params, perm
from otflens.api.routes.tables import ct_dep
from otflens.config import DATA_DIR
from otflens.db.models import (
    AlertChannel,
    AlertDelivery,
    AlertRule,
    AuditLog,
    ConfigDocument,
    GoldenFixture,
    Investigation,
    Job,
    SavedFilter,
    User,
)
from otflens.db.session import session_scope
from otflens.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from otflens.plugins.base import get_registry
from otflens.secure import redact
from otflens.services import alerts, config_docs, exports, jobs, resolver
from otflens.services.connections import store_secret
from otflens.services.diff import snapshot_diff
from otflens.services.job_handlers import artifact_path, diagnostics_for

router = APIRouter(prefix="/api/v1", tags=["workspace"])


# ----------------------------------------------------------------------------- jobs
@router.get("/jobs/{job_id}", tags=["jobs"], summary="Job status, progress and result")
def get_job(job_id: str, db: Session = Depends(get_db), user: User = Depends(perm("jobs:read"))):
    job = db.get(Job, job_id)
    if job is None or (job.username != user.username and user.role != "admin"):
        raise NotFound("Job not found")
    return jobs.job_view(job)


@router.get("/jobs/{job_id}/events", tags=["jobs"], summary="Server-sent events with progress until the job finishes")
async def job_events(job_id: str, request: Request, user: User = Depends(perm("jobs:read"))):
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None or (job.username != user.username and user.role != "admin"):
            raise NotFound("Job not found")

    async def gen():
        last = None
        while True:
            if await request.is_disconnected():
                return
            with session_scope() as db:
                j = db.get(Job, job_id)
                view = jobs.job_view(j) if j else None
            if view is None:
                return
            sig = (view["status"], round(view["progress"], 3), view["message"])
            if sig != last:
                last = sig
                yield f"event: progress\ndata: {json.dumps(view, default=str)}\n\n"
            if view["status"] in ("completed", "failed", "cancelled"):
                return
            await asyncio.sleep(0.7)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/jobs/{job_id}/cancel", tags=["jobs"], summary="Request cancellation")
def cancel_job(job_id: str, db: Session = Depends(get_db), user: User = Depends(perm("jobs:run"))):
    job = db.get(Job, job_id)
    if job is None or (job.username != user.username and user.role != "admin"):
        raise NotFound("Job not found")
    return {"cancel_requested": jobs.cancel(job_id)}


@router.get("/artifacts/{name}", tags=["jobs"], summary="Download a generated report/export artifact")
def artifact(name: str, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("reports:generate"))):
    p = artifact_path(name)
    kind = "report" if name.startswith("report-") else "export"
    audit(db, request, user, f"{kind}.download", target_type="artifact", target=name)
    media = {".html": "text/html", ".pdf": "application/pdf", ".zip": "application/zip"}.get(p.suffix, "application/octet-stream")
    return FileResponse(p, media_type=media, filename=p.name)


# ----------------------------------------------------------------------------- reports & exports
class ReportIn(BaseModel):
    format: str = Field("html", pattern="^(html|pdf)$")
    include_storage: bool = True
    include_diagnostics: bool = True
    compare_snapshots: tuple[str, str] | None = None
    background: bool = True


@router.post("/tables/{table_ref}/reports", tags=["reports"], summary="Generate a self-contained HTML or PDF report")
def create_report(table_ref: str, body: ReportIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("reports:generate")), ct=Depends(ct_dep)):
    comparisons = []
    if body.compare_snapshots:
        d = snapshot_diff(ct.handle, *body.compare_snapshots)
        comparisons.append({"title": f"Snapshot {d.from_id} -> {d.to_id}", "body": json.dumps({"summary_changes": d.summary_changes, "totals": d.totals,
                                                                                         "schema_changes": [c.model_dump() for c in d.schema_changes]}, indent=2, default=str)})
    audit(db, request, user, "report.generate", target_type="table", target=table_ref, details={"format": body.format})
    job_id = jobs.submit("report", {"table_ref": table_ref, "format": body.format, "include_storage": body.include_storage,
                                    "include_diagnostics": body.include_diagnostics, "comparisons": comparisons}, user.username)
    if body.background:
        return {"job_id": job_id}
    db.commit()
    from otflens.services.jobs import job_view

    for _ in range(600):
        with session_scope() as s:
            j = s.get(Job, job_id)
            if j and j.status in ("completed", "failed", "cancelled"):
                return job_view(j)
        import time

        time.sleep(0.2)
    raise ValidationFailed("Report generation timed out; use background=true")


@router.get("/tables/{table_ref}/export/files.csv", tags=["exports"], summary="CSV file inventory (streamed)")
def export_files(table_ref: str, request: Request, snapshot_id: str | None = None, db: Session = Depends(get_db), user: User = Depends(perm("downloads:files")), ct=Depends(ct_dep)):
    audit(db, request, user, "export.files_csv", target_type="table", target=table_ref)
    db.commit()
    return StreamingResponse(exports.files_csv(ct.handle, snapshot_id), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="files.csv"'})


@router.get("/tables/{table_ref}/export/snapshots.csv", tags=["exports"], summary="CSV snapshot list")
def export_snapshots(table_ref: str, user: User = Depends(perm("downloads:files")), ct=Depends(ct_dep)):
    return PlainTextResponse(exports.snapshots_csv(ct.handle), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="snapshots.csv"'})


@router.get("/tables/{table_ref}/export/metadata.json", tags=["exports"], summary="The current metadata.json exactly as parsed")
def export_metadata_json(table_ref: str, user: User = Depends(perm("downloads:files")), ct=Depends(ct_dep)):
    return PlainTextResponse(json.dumps(ct.handle.md.raw, indent=2), media_type="application/json", headers={"Content-Disposition": 'attachment; filename="metadata.json"'})


@router.get("/tables/{table_ref}/export/diagnostics.json", tags=["exports"], summary="Diagnostics as JSON")
def export_diag(table_ref: str, db: Session = Depends(get_db), user: User = Depends(perm("downloads:files"))):
    out = diagnostics_for(db, user, table_ref)
    return PlainTextResponse(json.dumps(out, indent=2, default=str), media_type="application/json", headers={"Content-Disposition": 'attachment; filename="diagnostics.json"'})


@router.get("/tables/{table_ref}/export/diff.json", tags=["exports"], summary="Snapshot diff export")
def export_diff(table_ref: str, from_id: str, to_id: str, user: User = Depends(perm("downloads:files")), ct=Depends(ct_dep)):
    d = snapshot_diff(ct.handle, from_id, to_id, limit=5000)
    return PlainTextResponse(d.model_dump_json(indent=2), media_type="application/json", headers={"Content-Disposition": 'attachment; filename="snapshot-diff.json"'})


@router.post("/tables/{table_ref}/export/zip", tags=["exports"], summary="Full metadata ZIP (background job): metadata.json, decoded manifests, inventories, sanitized config")
def export_zip(table_ref: str, include_diagnostics: bool = True, request: Request = None, db: Session = Depends(get_db), user: User = Depends(perm("downloads:files"))):  # type: ignore[assignment]
    audit(db, request, user, "export.zip", target_type="table", target=table_ref)
    return {"job_id": jobs.submit("export_zip", {"table_ref": table_ref, "include_diagnostics": include_diagnostics}, user.username)}


# ----------------------------------------------------------------------------- golden fixtures
@router.post("/tables/{table_ref}/golden", tags=["golden"], summary="Export a sanitised golden representation (optionally save it)")
def golden_export(table_ref: str, name: str | None = None, include_diagnostics: bool = False, db: Session = Depends(get_db), user: User = Depends(perm("investigations:write")), ct=Depends(ct_dep)):
    diag = diagnostics_for(db, user, table_ref, include_storage=False) if include_diagnostics else None
    g = exports.build_golden(ct.handle, diagnostics=diag)
    if name:
        row = db.scalar(select(GoldenFixture).where(GoldenFixture.name == name))
        if row:
            row.payload, row.table_ref, row.created_by = g, table_ref, user.username
        else:
            db.add(GoldenFixture(name=name, table_ref=table_ref, payload=g, created_by=user.username))
    return g


class GoldenCompareIn(BaseModel):
    golden: dict[str, Any] | None = None
    name: str | None = None
    tolerance: float = Field(0.0, ge=0, le=1)
    include_diagnostics: bool = False


@router.post("/tables/{table_ref}/golden/compare", tags=["golden"], summary="Compare current metadata with a golden fixture (CI regression)")
def golden_compare(table_ref: str, body: GoldenCompareIn, db: Session = Depends(get_db), user: User = Depends(perm("tables:read")), ct=Depends(ct_dep)):
    golden = body.golden
    if golden is None and body.name:
        row = db.scalar(select(GoldenFixture).where(GoldenFixture.name == body.name))
        if row is None:
            raise NotFound("Golden fixture not found")
        golden = row.payload
    if golden is None:
        raise ValidationFailed("Provide 'golden' or 'name'")
    diag = diagnostics_for(db, user, table_ref, include_storage=False) if body.include_diagnostics else None
    return exports.compare_golden(golden, exports.build_golden(ct.handle, diagnostics=diag), tolerance=body.tolerance)


@router.get("/golden", tags=["golden"], summary="Saved golden fixtures")
def list_golden(db: Session = Depends(get_db), _: User = Depends(perm("tables:read"))):
    return {"items": [{"name": g.name, "table_ref": g.table_ref, "created_by": g.created_by, "created_at": g.created_at.isoformat()} for g in db.scalars(select(GoldenFixture)).all()]}


# ----------------------------------------------------------------------------- investigations & saved filters
class InvestigationIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    table_ref: str
    snapshot_id: str | None = None
    selected_nodes: list[str] = Field(default_factory=list)
    filters: dict[str, Any] = Field(default_factory=dict)
    comparisons: list[dict[str, Any]] = Field(default_factory=list)
    diagnostics: dict[str, Any] | None = None
    notes: str = ""
    shared: bool = False


def _inv_view(i: Investigation, owner: str | None = None) -> dict[str, Any]:
    p = i.payload or {}
    return {"id": i.id, "name": i.name, "owner": owner, "owner_id": i.owner_id, "shared": i.shared, "table_ref": i.table_ref, "snapshot_id": i.snapshot_id,
            "selected_nodes": p.get("selected_nodes", []), "filters": p.get("filters", {}), "comparisons": p.get("comparisons", []),
            "diagnostics": p.get("diagnostics"), "notes": i.notes, "created_at": i.created_at.isoformat(), "updated_at": i.updated_at.isoformat()}


def _can_see(i: Investigation, user: User) -> bool:
    return user.role == "admin" or i.owner_id == user.id or i.shared


@router.get("/investigations", tags=["investigations"], summary="Your investigations and ones shared with you")
def list_investigations(table_ref: str | None = None, db: Session = Depends(get_db), user: User = Depends(perm("investigations:read"))):
    names = {u.id: u.username for u in db.scalars(select(User)).all()}
    rows = [i for i in db.scalars(select(Investigation).order_by(Investigation.updated_at.desc())).all() if _can_see(i, user) and (not table_ref or i.table_ref == table_ref)]
    return {"items": [_inv_view(i, names.get(i.owner_id)) for i in rows]}


@router.post("/investigations", tags=["investigations"], status_code=201, summary="Save a named investigation")
def create_investigation(body: InvestigationIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("investigations:write"))):
    inv = Investigation(name=body.name, owner_id=user.id, shared=body.shared, table_ref=body.table_ref, snapshot_id=body.snapshot_id, notes=body.notes,
                        payload={"selected_nodes": body.selected_nodes, "filters": body.filters, "comparisons": body.comparisons, "diagnostics": body.diagnostics,
                                 "saved_at": datetime.now(UTC).isoformat()})
    db.add(inv)
    db.flush()
    if body.shared:
        audit(db, request, user, "investigation.share", target_type="investigation", target=str(inv.id))
    return _inv_view(inv, user.username)


@router.get("/investigations/{inv_id}", tags=["investigations"])
def get_investigation(inv_id: int, db: Session = Depends(get_db), user: User = Depends(perm("investigations:read"))):
    inv = db.get(Investigation, inv_id)
    if inv is None or not _can_see(inv, user):
        raise NotFound("Investigation not found")
    owner = db.get(User, inv.owner_id)
    return _inv_view(inv, owner.username if owner else None)


@router.put("/investigations/{inv_id}", tags=["investigations"])
def update_investigation(inv_id: int, body: InvestigationIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("investigations:write"))):
    inv = db.get(Investigation, inv_id)
    if inv is None or not _can_see(inv, user):
        raise NotFound("Investigation not found")
    if inv.owner_id != user.id and user.role != "admin":
        raise PermissionDenied("Only the owner can modify a shared investigation")
    was_shared = inv.shared
    inv.name, inv.table_ref, inv.snapshot_id, inv.notes, inv.shared = body.name, body.table_ref, body.snapshot_id, body.notes, body.shared
    inv.payload = {"selected_nodes": body.selected_nodes, "filters": body.filters, "comparisons": body.comparisons, "diagnostics": body.diagnostics,
                   "saved_at": datetime.now(UTC).isoformat()}
    if body.shared != was_shared:
        audit(db, request, user, "investigation.share" if body.shared else "investigation.unshare", target_type="investigation", target=str(inv.id))
    return _inv_view(inv, user.username)


@router.delete("/investigations/{inv_id}", tags=["investigations"], status_code=204)
def delete_investigation(inv_id: int, db: Session = Depends(get_db), user: User = Depends(perm("investigations:write"))):
    inv = db.get(Investigation, inv_id)
    if inv is None or not _can_see(inv, user):
        raise NotFound("Investigation not found")
    if inv.owner_id != user.id and user.role != "admin":
        raise PermissionDenied("Only the owner can delete an investigation")
    db.delete(inv)


class FilterIn(BaseModel):
    scope: str = Field(max_length=40)
    name: str = Field(max_length=160)
    payload: dict[str, Any]


@router.get("/saved-filters", tags=["investigations"])
def list_filters(scope: str | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)):
    q = select(SavedFilter).where(SavedFilter.user_id == user.id)
    if scope:
        q = q.where(SavedFilter.scope == scope)
    return {"items": [{"id": f.id, "scope": f.scope, "name": f.name, "payload": f.payload} for f in db.scalars(q).all()]}


@router.post("/saved-filters", tags=["investigations"], status_code=201)
def save_filter(body: FilterIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    f = SavedFilter(user_id=user.id, scope=body.scope, name=body.name, payload=body.payload)
    db.add(f)
    db.flush()
    return {"id": f.id}


@router.delete("/saved-filters/{fid}", tags=["investigations"], status_code=204)
def delete_filter(fid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    db.execute(delete(SavedFilter).where(SavedFilter.id == fid, SavedFilter.user_id == user.id))


# ----------------------------------------------------------------------------- alerts
class ChannelIn(BaseModel):
    name: str
    kind: str = Field(pattern="^(slack|teams|webhook)$")
    url: str | None = None
    url_ref: str | None = None
    enabled: bool = True


class RuleIn(BaseModel):
    name: str
    table_ref: str
    kind: str
    config: dict[str, Any] = Field(default_factory=dict)
    channel_ids: list[int] = Field(default_factory=list)
    interval_minutes: int = Field(15, ge=1, le=1440)
    enabled: bool = True


@router.get("/alerts/channels", tags=["alerts"])
def list_channels(db: Session = Depends(get_db), _: User = Depends(perm("alerts:read"))):
    return {"items": [{"id": c.id, "name": c.name, "kind": c.kind, "url_ref": c.url_ref, "enabled": c.enabled} for c in db.scalars(select(AlertChannel)).all()]}


@router.post("/alerts/channels", tags=["alerts"], status_code=201, summary="Create a webhook channel (the URL is stored encrypted, never returned)")
def create_channel(body: ChannelIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("alerts:write"))):
    if not body.url and not body.url_ref:
        raise ValidationFailed("Provide 'url' or 'url_ref'")
    ref = body.url_ref or store_secret(db, f"webhook-{body.name}-{int(datetime.now(UTC).timestamp())}", body.url or "", user.id)
    ch = AlertChannel(name=body.name, kind=body.kind, url_ref=ref, enabled=body.enabled, owner_id=user.id)
    db.add(ch)
    db.flush()
    audit(db, request, user, "alert.channel_create", target_type="alert_channel", target=str(ch.id))
    return {"id": ch.id, "name": ch.name, "kind": ch.kind, "url_ref": ch.url_ref}


@router.delete("/alerts/channels/{cid}", tags=["alerts"], status_code=204)
def delete_channel(cid: int, db: Session = Depends(get_db), _: User = Depends(perm("alerts:write"))):
    db.execute(delete(AlertChannel).where(AlertChannel.id == cid))


@router.get("/alerts/rules", tags=["alerts"])
def list_rules(db: Session = Depends(get_db), _: User = Depends(perm("alerts:read"))):
    return {"items": [{"id": r.id, "name": r.name, "table_ref": r.table_ref, "kind": r.kind, "config": r.config, "channel_ids": r.channel_ids, "enabled": r.enabled,
                       "interval_minutes": r.interval_minutes, "last_run_at": r.last_run_at.isoformat() if r.last_run_at else None} for r in db.scalars(select(AlertRule)).all()]}


@router.post("/alerts/rules", tags=["alerts"], status_code=201)
def create_rule(body: RuleIn, db: Session = Depends(get_db), user: User = Depends(perm("alerts:write"))):
    alerts.validate_rule(body.kind, body.config)
    resolver.load_table(db, user, body.table_ref)
    r = AlertRule(name=body.name, table_ref=body.table_ref, kind=body.kind, config=body.config, channel_ids=body.channel_ids, enabled=body.enabled,
                  interval_minutes=body.interval_minutes, owner_id=user.id)
    db.add(r)
    db.flush()
    return {"id": r.id}


@router.delete("/alerts/rules/{rid}", tags=["alerts"], status_code=204)
def delete_rule(rid: int, db: Session = Depends(get_db), _: User = Depends(perm("alerts:write"))):
    db.execute(delete(AlertRule).where(AlertRule.id == rid))


@router.post("/alerts/rules/{rid}/run", tags=["alerts"], summary="Evaluate a rule now (first run records the baseline). test=true sends a test notification")
def run_rule(rid: int, test: bool = False, db: Session = Depends(get_db), user: User = Depends(perm("alerts:write"))):
    r = db.get(AlertRule, rid)
    if r is None:
        raise NotFound("Rule not found")
    owner = db.get(User, r.owner_id) or user
    return alerts.run_rule(db, r, owner=owner, force_event=test)


@router.get("/alerts/deliveries", tags=["alerts"], summary="Delivery log")
def deliveries(page: Page = Depends(page_params), db: Session = Depends(get_db), _: User = Depends(perm("alerts:read"))):
    rows = db.scalars(select(AlertDelivery).order_by(AlertDelivery.ts.desc()).offset(page.offset).limit(page.limit)).all()
    return envelope([{"id": d.id, "rule_id": d.rule_id, "channel_id": d.channel_id, "ts": d.ts.isoformat(), "status": d.status, "attempts": d.attempts,
                      "response_code": d.response_code, "error": d.error, "summary": d.summary} for d in rows], len(rows), page)


# ----------------------------------------------------------------------------- administration
@router.get("/admin/settings", tags=["admin"], summary="Effective administrator-configurable settings")
def get_settings_api(db: Session = Depends(get_db), _: User = Depends(perm("admin:settings"))):
    return resolver.effective_settings(db)


@router.put("/admin/settings", tags=["admin"], summary="Update limits, thresholds and scoring")
def put_settings(body: dict[str, Any], request: Request, db: Session = Depends(get_db), user: User = Depends(perm("admin:settings"))):
    out = resolver.update_settings(db, body, user.username)
    audit(db, request, user, "admin.settings_update", target_type="settings", details=body)
    return out


@router.get("/admin/audit", tags=["admin"], summary="Audit log (secrets are never recorded)")
def audit_log(action: str | None = None, username: str | None = None, page: Page = Depends(page_params), db: Session = Depends(get_db), _: User = Depends(perm("audit:read"))):
    q = select(AuditLog)
    if action:
        q = q.where(AuditLog.action.like(f"{action}%"))
    if username:
        q = q.where(AuditLog.username == username)
    rows = db.scalars(q.order_by(AuditLog.ts.desc()).offset(page.offset).limit(page.limit)).all()
    from sqlalchemy import func

    total = db.scalar(select(func.count()).select_from(q.subquery()))
    return envelope([{"id": a.id, "ts": a.ts.isoformat(), "user": a.username, "action": a.action, "target_type": a.target_type, "target": a.target, "ip": a.ip,
                      "correlation_id": a.correlation_id, "details": a.details} for a in rows], total or 0, page)


@router.post("/admin/audit/prune", tags=["admin"], summary="Apply the audit retention policy")
def prune_audit(db: Session = Depends(get_db), user: User = Depends(perm("admin:settings"))):
    from otflens.config import get_settings

    cutoff = datetime.now(UTC) - timedelta(days=get_settings().audit_retention_days)
    n = db.execute(delete(AuditLog).where(AuditLog.ts < cutoff)).rowcount  # type: ignore[attr-defined]
    return {"deleted": n, "cutoff": cutoff.isoformat()}


@router.get("/admin/config-documents/{name}", tags=["admin"], summary="Versioned rule documents (compat rules, SQL profiles, DDL templates)")
def get_config_doc(name: str, _: User = Depends(perm("admin:settings"))):
    text, source = config_docs.raw_document(name)
    return {"name": name, "source": source, "text": text}


class DocIn(BaseModel):
    text: str


@router.put("/admin/config-documents/{name}", tags=["admin"], summary="Replace a rule document at runtime (validated; no code change needed)")
def put_config_doc(name: str, body: DocIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("admin:settings"))):
    config_docs.validate_document(name, body.text)
    row = db.get(ConfigDocument, name)
    if row:
        row.text, row.updated_by = body.text, user.username
    else:
        db.add(ConfigDocument(name=name, text=body.text, updated_by=user.username))
    audit(db, request, user, "admin.config_document_update", target_type="config_document", target=name)
    return {"name": name, "source": "admin-override"}


@router.delete("/admin/config-documents/{name}", tags=["admin"], status_code=204, summary="Revert to the packaged default")
def reset_config_doc(name: str, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("admin:settings"))):
    db.execute(delete(ConfigDocument).where(ConfigDocument.name == name))
    audit(db, request, user, "admin.config_document_reset", target_type="config_document", target=name)


# ----------------------------------------------------------------------------- system
@router.get("/capabilities", tags=["system"], summary="Installed plugins: formats, catalogs, readers, diagnostics (the UI only shows what is supported)")
def capabilities(user: User = Depends(current_user)):
    from otflens.config import get_settings

    reg = get_registry()
    s = get_settings()
    return {
        "formats": [{"format": f.value, "name": p.display_name, "status": p.status} for f, p in reg.formats.items()],
        "catalogs": [{"type": t, "name": getattr(c, "display_name", t)} for t, c in reg.catalogs.items()] + [{"type": "path", "name": "Path-only access"}],
        "storage": [{"type": "s3", "name": "Amazon S3 / S3-compatible"}, {"type": "minio", "name": "MinIO"}, {"type": "local", "name": "Local filesystem (allow-listed roots)"}],
        "readers": [{"name": r.name, "extensions": list(r.extensions)} for r in reg.readers],
        "diagnostics": [{"id": d.id, "title": d.title, "category": d.category, "dimension": d.health_dimension, "formats": [f.value for f in d.applicable_formats]}
                        for d in reg.diagnostics.values()],
        "demo_mode": s.demo_mode, "jobs_mode": s.jobs_mode, "limits": {"max_row_preview": s.max_row_preview, "max_download_bytes": s.max_download_bytes},
    }


@router.get("/guides", tags=["system"], summary="Setup guides for every supported catalog and storage provider")
def guides(_: User = Depends(current_user)):
    d = DATA_DIR / "guides"
    return {"items": [{"name": p.stem, "title": p.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()} for p in sorted(d.glob("*.md"))] if d.is_dir() else []}


@router.get("/guides/{name}", tags=["system"])
def guide(name: str, _: User = Depends(current_user)):
    p = (DATA_DIR / "guides" / f"{name}.md")
    if not p.is_file() or p.resolve().parent != (DATA_DIR / "guides").resolve():
        raise NotFound("Guide not found")
    return PlainTextResponse(p.read_text(encoding="utf-8"), media_type="text/markdown")


_ = (redact, Conflict)
