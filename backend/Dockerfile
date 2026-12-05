# syntax=docker/dockerfile:1.7
# OTF Lens backend + worker image (same image, different command).

# ---- builder: resolve and install dependencies into a virtualenv ----
FROM python:3.12-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libpq-dev libffi-dev \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /build

# Dependency layer: only re-runs when the lock file changes.
COPY requirements.lock ./
# The lock is frozen on a Windows dev machine; drop Windows-only packages.
RUN grep -viE '^(pywin32|pywinpty|pypiwin32)==' requirements.lock > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt

# Application layer.
# Source tree is filtered by .dockerignore (no tests, caches, venvs).
COPY . .
RUN pip install --no-cache-dir --no-deps .

# ---- runtime ----
FROM python:3.12-slim AS runtime

ARG APP_VERSION=0.0.0
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="otflens-backend" \
      org.opencontainers.image.description="OTF Lens API and Celery worker" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.source="https://github.com/OWNER/otf-lens"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    HOME=/tmp \
    TMPDIR=/tmp \
    OTFLENS_CACHE_DIR=/var/cache/otflens \
    OTFLENS_ENV=production

RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 tini curl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 otflens \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin otflens \
    && mkdir -p /var/cache/otflens /app \
    && chown -R 10001:10001 /var/cache/otflens

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
# Alembic config and migrations are not part of the installed package.
COPY --chown=10001:10001 alembic.ini ./alembic.ini
COPY --chown=10001:10001 alembic ./alembic
COPY --chown=10001:10001 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh && chmod 0555 /usr/local/bin/docker-entrypoint.sh

USER 10001:10001

# Writable paths when the root filesystem is read-only.
VOLUME ["/var/cache/otflens", "/tmp"]

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD curl --fail --silent --show-error http://127.0.0.1:8000/healthz || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/docker-entrypoint.sh"]
CMD ["uvicorn", "otflens.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
