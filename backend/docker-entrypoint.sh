#!/bin/sh
# OTF Lens container entrypoint.
# - Optionally runs Alembic migrations (OTFLENS_RUN_MIGRATIONS=true) before the API starts.
# - Loads *_FILE style secrets (e.g. OTFLENS_SECRET_KEY_FILE=/run/secrets/secret_key).
# - Then execs the given command (uvicorn by default; celery for the worker).
set -eu

# Export VAR from VAR_FILE if VAR is unset and the file exists.
load_file_secret() {
    var="$1"
    file_var="${var}_FILE"
    eval "file_path=\${${file_var}:-}"
    eval "current=\${${var}:-}"
    if [ -n "$file_path" ] && [ -z "$current" ]; then
        if [ ! -r "$file_path" ]; then
            echo "entrypoint: ${file_var} points to unreadable file: ${file_path}" >&2
            exit 1
        fi
        value="$(cat "$file_path")"
        export "${var}=${value}"
    fi
}

for v in OTFLENS_SECRET_KEY OTFLENS_DATABASE_URL OTFLENS_REDIS_URL OTFLENS_CELERY_BROKER_URL \
         OTFLENS_BOOTSTRAP_ADMIN_PASSWORD OTFLENS_OIDC_CLIENT_SECRET OTFLENS_DEMO_S3_SECRET_KEY; do
    load_file_secret "$v"
done

if [ "${OTFLENS_ENV:-production}" = "production" ] && [ -z "${OTFLENS_SECRET_KEY:-}" ]; then
    echo "entrypoint: OTFLENS_SECRET_KEY is required when OTFLENS_ENV=production" >&2
    exit 1
fi

mkdir -p "${OTFLENS_CACHE_DIR:-/var/cache/otflens}" 2>/dev/null || true

# Only the API container migrates; the worker command is never prefixed with uvicorn.
case "${1:-}" in
    uvicorn)
        if [ "${OTFLENS_RUN_MIGRATIONS:-false}" = "true" ]; then
            echo "entrypoint: running database migrations (alembic upgrade head)"
            alembic upgrade head
        fi
        ;;
esac

if [ "${1:-}" = "worker" ]; then
    shift
    set -- celery -A otflens.worker.celery_app worker --loglevel=INFO \
        --concurrency="${OTFLENS_WORKER_CONCURRENCY:-4}" "$@"
fi

exec "$@"
