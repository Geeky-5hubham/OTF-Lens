"""Background job handlers (executed in the API process thread pool or in a Celery worker)."""

from __future__ import annotations

import base64
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import select

from otflens.cache import get_json, make_key, set_json
from otflens.db.models import DiagnosticRun, User
from otflens.db.session import session_scope
from otflens.domain.models import TableFormat
from otflens.errors import NotFound
from otflens.services import exports, jobs, reports, resolver, storage_tree, table_service
from otflens.services.connections import get_connection, public_view
from otflens.services.diagnostics import run_diagnostics


def job_artifact_dir() -> Path:
    d = Path(os.environ.get("OTFLENS_CACHE_DIR") or Path(tempfile.gettempdir()) / "otflens-cache") / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _user(db, username: str | None) -> User:
    user = db.scalar(select(User).where(User.username == username)) if username else None
    if user is None:
        raise NotFound("Job owner no longer exists")
    return user


def _delta_diagnostics_for(db, user: User, table_ref: str, ct, *, snapshot_id: str | None, include_storage: bool, progress, cancel, use_cache: bool) -> dict[str, Any]:
    from otflens.services.delta_diagnostics import run_delta_diagnostics

    th, sc = resolver.thresholds(db), resolver.scoring(db)
    handle = ct.handle
    location = handle.table().metadata_location or handle.location
    key = make_key("delta-diagnostics", location, version=snapshot_id, storage=include_storage, th=th, sc=sc)
    if use_cache and (hit := get_json(key, "diagnostics")):
        return hit
    out = run_delta_diagnostics(handle, ct.storage, version=snapshot_id, thresholds=th, scoring=sc, include_storage=include_storage,
                                progress=progress, cancel=cancel).to_dict()
    out["metadata_location"] = location
    row = DiagnosticRun(table_ref=table_ref, snapshot_id=out["snapshot_id"], metadata_location=location, overall=out["health"]["overall"], report=out, username=user.username)
    db.add(row)
    db.flush()
    out["run_id"] = row.id
    set_json(key, out)
    return out


def diagnostics_for(db, user: User, table_ref: str, *, snapshot_id: str | None = None, include_storage: bool = True, progress=None, cancel=None,
                    use_cache: bool = True) -> dict[str, Any]:
    ct = resolver.load_table(db, user, table_ref)
    if ct.handle.format == TableFormat.DELTA:
        return _delta_diagnostics_for(db, user, table_ref, ct, snapshot_id=snapshot_id, include_storage=include_storage, progress=progress, cancel=cancel, use_cache=use_cache)
    table_service.require_iceberg(ct.handle, "Diagnostics")
    th, sc = resolver.thresholds(db), resolver.scoring(db)
    key = make_key("diagnostics", ct.handle.md.metadata_location or "", snapshot_id=snapshot_id, storage=include_storage, th=th, sc=sc)
    if use_cache and (hit := get_json(key, "diagnostics")):
        return hit
    sid = int(snapshot_id) if snapshot_id else None
    report = run_diagnostics(ct.handle, ct.storage, thresholds=th, scoring=sc, snapshot_id=sid, include_storage=include_storage, progress=progress, cancel=cancel)
    out = report.to_dict()
    out["metadata_location"] = ct.handle.md.metadata_location
    with_ref = DiagnosticRun(table_ref=table_ref, snapshot_id=out["snapshot_id"], metadata_location=out["metadata_location"], overall=out["health"]["overall"],
                             report=out, username=user.username)
    db.add(with_ref)
    db.flush()
    out["run_id"] = with_ref.id
    set_json(key, out)
    return out


@jobs.handler("diagnostics")
def _diagnostics(ctx: jobs.JobContext) -> dict[str, Any]:
    p = ctx.params
    with session_scope() as db:
        user = _user(db, ctx.username)
        return diagnostics_for(db, user, p["table_ref"], snapshot_id=p.get("snapshot_id"), include_storage=p.get("include_storage", True),
                               progress=ctx.progress, cancel=ctx.check_cancel, use_cache=False)


@jobs.handler("storage_scan")
def _storage_scan(ctx: jobs.JobContext) -> dict[str, Any]:
    p = ctx.params
    with session_scope() as db:
        user = _user(db, ctx.username)
        ct = resolver.load_iceberg_table(db, user, p["table_ref"], "Storage scan")
    info = storage_tree.ensure_paths(ct.handle, ct.storage, progress=ctx.progress, cancel=ctx.check_cancel, force=True,
                                     max_objects=int(p.get("max_objects", 2_000_000)))
    return {"storage": info, "summary": storage_tree.summary(ct.handle)}


@jobs.handler("index_build")
def _index_build(ctx: jobs.JobContext) -> dict[str, Any]:
    with session_scope() as db:
        user = _user(db, ctx.username)
        ct = resolver.load_iceberg_table(db, user, ctx.params["table_ref"], "Index build")
    ct.handle.ensure_index(progress=ctx.progress, cancel=ctx.check_cancel)
    return {"indexed": True, "manifests": ct.handle.index().scalar("SELECT COUNT(*) FROM manifests"),
            "entries": ct.handle.index().scalar("SELECT COUNT(*) FROM entries")}


@jobs.handler("report")
def _report(ctx: jobs.JobContext) -> dict[str, Any]:
    p = ctx.params
    fmt = p.get("format", "html")
    with session_scope() as db:
        user = _user(db, ctx.username)
        ctx.progress(0.05, "Loading table")
        ct = resolver.load_iceberg_table(db, user, p["table_ref"], "Reports")
        diag = diagnostics_for(db, user, p["table_ref"], include_storage=p.get("include_storage", True),
                               progress=lambda f, m: ctx.progress(0.05 + f * 0.8, m), cancel=ctx.check_cancel) if p.get("include_diagnostics", True) else None
        comparisons = p.get("comparisons") or []
        th = resolver.thresholds(db)
    data = reports.build_report_data(ct.handle, diagnostics=diag, comparisons=comparisons, generated_by=ctx.username, thresholds=th,
                                     include_storage=p.get("include_storage", True))
    ctx.progress(0.92, "Rendering")
    name = f"report-{ctx.job_id}.{fmt}"
    path = job_artifact_dir() / name
    if fmt == "pdf":
        path.write_bytes(reports.render_pdf(data))
        media = "application/pdf"
    else:
        path.write_text(reports.render_html(data), encoding="utf-8")
        media = "text/html"
    return {"artifact": name, "media_type": media, "bytes": path.stat().st_size}


@jobs.handler("export_zip")
def _export_zip(ctx: jobs.JobContext) -> dict[str, Any]:
    p = ctx.params
    with session_scope() as db:
        user = _user(db, ctx.username)
        ct = resolver.load_iceberg_table(db, user, p["table_ref"], "Metadata export")
        conn_id = int(p["table_ref"].split("~")[0])
        conn = public_view(get_connection(db, user, conn_id))
        diag = diagnostics_for(db, user, p["table_ref"], include_storage=False) if p.get("include_diagnostics") else None
    ctx.progress(0.3, "Decoding manifests")
    tmp = exports.metadata_zip(ct.handle, diagnostics=diag, connection=conn)
    name = f"export-{ctx.job_id}.zip"
    shutil.move(tmp, job_artifact_dir() / name)
    return {"artifact": name, "media_type": "application/zip", "bytes": (job_artifact_dir() / name).stat().st_size}


def artifact_path(name: str) -> Path:
    safe = Path(name).name
    if safe != name or not (safe.startswith(("report-", "export-"))):
        raise NotFound("Artifact not found")
    p = job_artifact_dir() / safe
    if not p.is_file():
        raise NotFound("Artifact not found or expired")
    return p


__all__ = ["diagnostics_for", "artifact_path", "base64"]
