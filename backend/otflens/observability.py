"""Prometheus metrics, structured JSON logging and correlation ids."""

from __future__ import annotations

import contextvars
import json
import logging
import sys
import time
import uuid
from datetime import UTC, datetime

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

correlation_id: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="-")

REGISTRY = CollectorRegistry()

HTTP_REQUESTS = Counter("otflens_http_requests_total", "HTTP requests", ["method", "route", "status"], registry=REGISTRY)
HTTP_LATENCY = Histogram(
    "otflens_http_request_seconds", "HTTP request latency", ["method", "route"], registry=REGISTRY,
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
STORAGE_READS = Counter("otflens_storage_reads_total", "Storage read operations", ["op", "scheme"], registry=REGISTRY)
STORAGE_BYTES = Counter("otflens_storage_read_bytes_total", "Bytes read from storage", ["scheme"], registry=REGISTRY)
STORAGE_ERRORS = Counter("otflens_storage_errors_total", "Storage errors", ["scheme", "code"], registry=REGISTRY)
CACHE_EVENTS = Counter("otflens_cache_events_total", "Cache hits/misses", ["cache", "result"], registry=REGISTRY)
JOBS = Counter("otflens_jobs_total", "Background jobs", ["kind", "status"], registry=REGISTRY)
JOBS_RUNNING = Gauge("otflens_jobs_running", "Running background jobs", registry=REGISTRY)
DIAGNOSTIC_SECONDS = Histogram("otflens_diagnostic_seconds", "Diagnostic execution time", ["diagnostic"], registry=REGISTRY)
DIAGNOSTIC_FINDINGS = Counter("otflens_diagnostic_findings_total", "Failed findings", ["diagnostic", "severity"], registry=REGISTRY)
MANIFEST_READS = Counter("otflens_manifest_reads_total", "Manifest files decoded", registry=REGISTRY)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        from otflens.secure import redact_text

        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact_text(record.getMessage()),
            "correlation_id": correlation_id.get(),
        }
        for key in ("route", "status", "duration_ms", "user", "job_id", "event"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    for noisy in ("botocore", "s3fs", "fsspec", "urllib3", "aiobotocore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def new_correlation_id() -> str:
    return uuid.uuid4().hex[:16]


class Timer:
    def __enter__(self):
        self.start = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.seconds = time.perf_counter() - self.start
        return False
