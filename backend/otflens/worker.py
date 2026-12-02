"""Celery application and tasks (used when OTFLENS_JOBS_MODE=celery)."""

from __future__ import annotations

from celery import Celery

from otflens.config import get_settings

_s = get_settings()
_broker = _s.celery_broker_url or _s.redis_url or "memory://"
celery_app = Celery("otflens", broker=_broker, backend=None)
celery_app.conf.update(
    task_acks_late=True, worker_prefetch_multiplier=1, task_track_started=True, broker_connection_retry_on_startup=True,
    task_time_limit=3600, task_soft_time_limit=3300, timezone="UTC",
    beat_schedule={"alerts-tick": {"task": "otflens.alerts_tick", "schedule": 60.0}},
)


@celery_app.task(name="otflens.run_job")
def run_job_task(job_id: str) -> None:
    from otflens.services import jobs

    jobs.run_job(job_id)


@celery_app.task(name="otflens.alerts_tick")
def alerts_tick() -> int:
    from otflens.db.session import session_scope
    from otflens.services import alerts

    with session_scope() as db:
        return len(alerts.tick(db))
