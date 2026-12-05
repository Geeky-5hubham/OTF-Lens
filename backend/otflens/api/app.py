"""FastAPI application factory."""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import select, text
from starlette.exceptions import HTTPException as StarletteHTTPException

from otflens import __version__
from otflens.cache import redis_status
from otflens.config import get_settings
from otflens.db.models import ConfigDocument
from otflens.db.session import get_engine, get_sessionmaker, init_db
from otflens.errors import OtfLensError, RateLimited
from otflens.observability import (
    HTTP_LATENCY,
    HTTP_REQUESTS,
    REGISTRY,
    configure_logging,
    correlation_id,
    new_correlation_id,
)
from otflens.secure import redact_text

log = logging.getLogger("otflens.api")


class RateLimiter:
    """Sliding-window limiter (per process). Behind several replicas the effective limit is per replica."""

    def __init__(self) -> None:
        self.hits: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, key: str, limit: int, window: float = 60.0) -> None:
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and q[0] < now - window:
                q.popleft()
            if len(q) >= limit:
                raise RateLimited("Too many requests", hint=f"Limit is {limit} requests per minute.")
            q.append(now)
            if len(self.hits) > 10_000:
                for k in [k for k, v in self.hits.items() if not v or v[-1] < now - window][:5000]:
                    self.hits.pop(k, None)


limiter = RateLimiter()


def _error_body(code: str, message: str, hint: str | None = None, details: dict | None = None) -> dict:
    return {"error": {"code": code, "message": redact_text(message), "hint": hint, "details": details or {}, "correlation_id": correlation_id.get()}}


def bootstrap() -> None:
    from otflens.auth.security import bootstrap_admin
    from otflens.services import config_docs, resolver

    init_db()
    s = get_sessionmaker()()
    try:
        generated = bootstrap_admin(s)
        if generated:
            log.warning("Bootstrap admin created. username=%s password=%s (set OTFLENS_BOOTSTRAP_ADMIN_PASSWORD to choose your own)", get_settings().bootstrap_admin_user, generated)
        resolver.apply_overrides(s)
        s.commit()
    finally:
        s.close()

    def provider(name: str) -> str | None:
        db = get_sessionmaker()()
        try:
            row = db.get(ConfigDocument, name)
            return row.text if row else None
        except Exception:  # noqa: BLE001 - an unreadable override must never break rule evaluation; the packaged default is used
            log.warning("config document override lookup failed; using packaged default")
            return None
        finally:
            db.close()

    config_docs.set_override_provider(provider)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.is_production and not settings.secret_key:
        raise RuntimeError("OTFLENS_SECRET_KEY must be set when OTFLENS_ENV=production")
    bootstrap()
    if settings.demo_mode:
        try:
            from otflens.demo.seed import ensure_demo_connection

            ensure_demo_connection()
        except Exception:  # noqa: BLE001 - demo setup must not prevent the API from starting
            log.exception("demo connection setup failed")
    stop = threading.Event()
    t = threading.Thread(target=_watch_loop, args=(stop,), daemon=True, name="otflens-watches")
    if settings.jobs_mode == "inline":
        t.start()
    yield
    stop.set()


def _watch_loop(stop: threading.Event) -> None:
    from otflens.services import alerts

    while not stop.wait(60):
        db = get_sessionmaker()()
        try:
            alerts.tick(db)
            db.commit()
        except Exception:  # noqa: BLE001
            log.exception("watch tick failed")
            db.rollback()
        finally:
            db.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="OTF Lens API", version=__version__, lifespan=lifespan, docs_url="/api/v1/docs", redoc_url="/api/v1/redoc",
                  openapi_url="/api/v1/openapi.json",
                  description="Open Table Format metadata explorer, analyzer and troubleshooting platform. All endpoints are read-only with respect to table data.")
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True, allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                       allow_headers=["authorization", "content-type", "x-requested-with", "x-request-id"])

    @app.middleware("http")
    async def observe(request: Request, call_next):
        cid = request.headers.get("x-request-id") or new_correlation_id()
        correlation_id.set(cid[:40])
        start = time.perf_counter()
        route = request.url.path
        try:
            ip = request.client.host if request.client else "?"
            if route.startswith("/api/v1/auth/login"):
                limiter.check(f"login:{ip}", settings.login_rate_limit_per_minute)
            elif route.startswith("/api/v1/"):
                limiter.check(f"api:{request.headers.get('authorization', '')[-24:] or request.cookies.get('otflens_session', '')[-24:] or ip}", settings.rate_limit_per_minute)
            response = await call_next(request)
        except RateLimited as exc:
            response = JSONResponse(_error_body(exc.code, exc.message, exc.hint), status_code=429)
        except OtfLensError as exc:  # raised from middleware-level code only
            response = JSONResponse(_error_body(exc.code, exc.message, exc.hint, exc.details), status_code=exc.status_code)
        dur = time.perf_counter() - start
        tmpl = request.scope.get("route")
        route_label = getattr(tmpl, "path", "unmatched")
        HTTP_REQUESTS.labels(request.method, route_label, str(response.status_code)).inc()
        HTTP_LATENCY.labels(request.method, route_label).observe(dur)
        response.headers["X-Request-ID"] = correlation_id.get()
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if route.startswith("/api/") and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        log.info("request", extra={"route": route, "status": response.status_code, "duration_ms": int(dur * 1000), "user": getattr(request.state, "user", None)})
        return response

    @app.exception_handler(OtfLensError)
    async def otf_error(_: Request, exc: OtfLensError):
        if exc.status_code >= 500:
            log.error("error %s: %s", exc.code, exc.message)
        return JSONResponse(_error_body(exc.code, exc.message, exc.hint, exc.details), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        errs = [{"loc": [str(x) for x in e["loc"]], "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse(_error_body("request_invalid", "Request validation failed", "Check the highlighted fields.", {"errors": errs}), status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException):
        return JSONResponse(_error_body("http_error", str(exc.detail)), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception):
        log.exception("unhandled error")
        return JSONResponse(_error_body("internal_error", "An unexpected error occurred", f"Quote correlation id {correlation_id.get()} to your administrator."), status_code=500)

    @app.get("/healthz", tags=["system"], summary="Liveness")
    def healthz():
        return {"status": "ok", "version": __version__}

    @app.get("/readyz", tags=["system"], summary="Readiness (database and cache)")
    def readyz():
        checks: dict[str, dict] = {}
        ok = True
        try:
            with get_engine().connect() as c:
                c.execute(text("SELECT 1"))
            checks["database"] = {"ok": True}
        except Exception as exc:  # noqa: BLE001
            ok = False
            checks["database"] = {"ok": False, "error": type(exc).__name__}
        r = redis_status()
        checks["redis"] = r
        if r["configured"] and not r["ok"]:
            ok = False
        return JSONResponse({"status": "ready" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503)

    if settings.metrics_enabled:
        @app.get("/metrics", tags=["system"], include_in_schema=False)
        def metrics():
            return PlainTextResponse(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)

    from otflens.api.routes import register_routes

    register_routes(app)
    if settings.frontend_dist:
        _mount_frontend(app, Path(settings.frontend_dist))
    _ = select
    return app


_RESERVED_PREFIXES = ("api/", "healthz", "readyz", "metrics")


def _mount_frontend(app: FastAPI, dist: Path) -> None:
    """Serve the built single-page app; unknown non-API paths fall back to index.html for client-side routing."""
    root = dist.resolve()
    index = root / "index.html"
    if not index.is_file():
        log.warning("frontend_dist %s has no index.html; web UI not served", root)
        return

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path == "api" or path.startswith(_RESERVED_PREFIXES):
            raise StarletteHTTPException(status_code=404, detail="Not Found")
        if path:
            candidate = (root / path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                immutable = path.startswith("assets/")
                cache = "public, max-age=31536000, immutable" if immutable else "public, max-age=3600"
                return FileResponse(candidate, headers={"Cache-Control": cache})
            if path.startswith("assets/"):
                raise StarletteHTTPException(status_code=404, detail="Not Found")
        return FileResponse(index, headers={"Cache-Control": "no-store"})


app = create_app()
