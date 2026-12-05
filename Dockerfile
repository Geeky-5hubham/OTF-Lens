# OTF Lens all-in-one image for single-container hosts (Google Cloud Run, etc.):
# the FastAPI backend also serves the built web UI, so one URL serves both.
# Required at runtime: OTFLENS_DATABASE_URL (Postgres), OTFLENS_SECRET_KEY, OTFLENS_BOOTSTRAP_ADMIN_PASSWORD.
# See docs/DEPLOY_CLOUD_RUN.md.

# ---- web UI ----
FROM node:20-alpine AS web
WORKDIR /web
ENV CI=true
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# Empty = same origin: the UI calls /api/v1 on the server that served it.
ENV VITE_API_BASE_URL=""
RUN npm run build

# ---- Python dependencies ----
FROM python:3.12-slim AS builder
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libpq-dev libffi-dev \
    && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /build
COPY backend/requirements.lock ./
# The lock is frozen on a Windows dev machine; drop Windows-only packages.
RUN grep -viE '^(pywin32|pywinpty|pypiwin32)==' requirements.lock > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt
COPY backend/ ./
RUN pip install --no-cache-dir --no-deps .

# ---- runtime ----
FROM python:3.12-slim AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    HOME=/tmp \
    TMPDIR=/tmp \
    PORT=8080 \
    OTFLENS_ENV=production \
    OTFLENS_CACHE_DIR=/tmp/otflens-cache \
    OTFLENS_FRONTEND_DIST=/app/web \
    OTFLENS_COOKIE_SECURE=true \
    OTFLENS_METRICS_ENABLED=false \
    OTFLENS_ALLOW_SERVER_SECRET_REFS=false \
    OTFLENS_JOBS_MODE=inline \
    FORWARDED_ALLOW_IPS="*"

RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 tini \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 otflens \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin otflens

COPY --from=builder /opt/venv /opt/venv
COPY --from=web /web/dist /app/web
WORKDIR /app
USER 10001:10001
EXPOSE 8080

# The platform's HTTPS front end is the only ingress, so forwarded client addresses are trusted.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sh", "-c", "if [ -z \"${OTFLENS_DATABASE_URL:-}\" ]; then echo 'OTFLENS_DATABASE_URL is required (container disk is not persistent)' >&2; exit 1; fi; exec uvicorn otflens.api.app:app --host 0.0.0.0 --port \"${PORT}\" --proxy-headers"]
