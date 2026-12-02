"""Background jobs: inline thread pool (default) or Celery. Progress, results and cancellation live in the database."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from otflens.config import get_settings
from otflens.db.models import Job
from otflens.db.session import session_scope
from otflens.errors import JobCancelled, NotFound, OtfLensError
from otflens.observability import JOBS, JOBS_RUNNING

log = logging.getLogger(__name__)
_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()


class JobContext:
    def __init__(self, job_id: str, params: dict[str, Any], username: str | None):
        self.job_id, self.params, self.username = job_id, params, username
        self._last_write = 0.0

    def progress(self, fraction: float, message: str = "") -> None:
        now = time.monotonic()
        if now - self._last_write < 0.4 and fraction < 1.0:
            return
        self._last_write = now
        with session_scope() as db:
            job = db.get(Job, self.job_id)
            if job:
                job.progress = max(0.0, min(1.0, fraction))
                job.message = message[:300]
                if job.cancel_requested:
                    raise JobCancelled("Job cancelled by user")

    def check_cancel(self) -> None:
        with session_scope() as db:
            job = db.get(Job, self.job_id)
            if job and job.cancel_requested:
                raise JobCancelled("Job cancelled by user")


Handler = Callable[[JobContext], dict[str, Any]]
HANDLERS: dict[str, Handler] = {}
LOCAL_KINDS = {"storage_scan", "index_build"}


def handler(kind: str):
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return deco


def _executor() -> ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=get_settings().worker_concurrency, thread_name_prefix="otflens-job")
        return _pool


def submit(kind: str, params: dict[str, Any], username: str | None) -> str:
    from otflens.services import job_handlers  # noqa: F401 - registers handlers

    if kind not in HANDLERS:
        raise NotFound(f"Unknown job kind '{kind}'")
    job_id = uuid.uuid4().hex[:24]
    with session_scope() as db:
        db.add(Job(id=job_id, kind=kind, params=params, username=username))
    JOBS.labels(kind, "queued").inc()
    s = get_settings()
    # Jobs whose output is node-local derived state (the per-table SQLite index / path comparison) always run in the API process
    # that serves the browsing endpoints; a separate worker pod would build state the API pod cannot see.
    if s.jobs_mode == "celery" and kind not in LOCAL_KINDS:
        from otflens.worker import run_job_task

        run_job_task.delay(job_id)
    else:
        _executor().submit(run_job, job_id)
    return job_id


def run_job(job_id: str) -> None:
    from otflens.services import job_handlers  # noqa: F401

    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None or job.status not in ("queued",):
            return
        job.status, job.started_at = "running", datetime.now(UTC)
        kind, params, username = job.kind, dict(job.params or {}), job.username
    JOBS_RUNNING.inc()
    ctx = JobContext(job_id, params, username)
    status, result, error = "completed", None, None
    try:
        result = HANDLERS[kind](ctx)
    except JobCancelled:
        status = "cancelled"
    except OtfLensError as exc:
        status, error = "failed", f"{exc.message}" + (f" - {exc.hint}" if exc.hint else "")
    except Exception as exc:  # noqa: BLE001 - recorded on the job row and logged with traceback
        log.exception("job %s (%s) crashed", job_id, kind)
        status, error = "failed", f"Unexpected error: {type(exc).__name__}"
    finally:
        JOBS_RUNNING.dec()
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job:
            job.status, job.result, job.error, job.finished_at = status, result, error, datetime.now(UTC)
            if status == "completed":
                job.progress, job.message = 1.0, "Done"
    JOBS.labels(kind, status).inc()


def job_view(job: Job) -> dict[str, Any]:
    return {
        "id": job.id, "kind": job.kind, "status": job.status, "progress": job.progress, "message": job.message, "error": job.error,
        "result": job.result if job.status == "completed" else None, "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None, "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "cancel_requested": job.cancel_requested,
    }


def cancel(job_id: str) -> bool:
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None:
            raise NotFound("Job not found")
        if job.status in ("completed", "failed", "cancelled"):
            return False
        job.cancel_requested = True
        if job.status == "queued":
            job.status, job.finished_at = "cancelled", datetime.now(UTC)
        return True
