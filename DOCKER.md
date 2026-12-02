# OTF Lens on Docker

> **Validation status (read first).** Docker was **not installed** on the machine where these files
> were written, so **no image was built and no container was started**. What *was* verified locally:
> all YAML parses, compose cross-references resolve (`deploy/validate.py`), shell scripts pass
> `bash -n`, and the smoke-test scripts work against a mock API. Everything else
> (`docker build`, `docker compose config/up`, `nginx -t`, Trivy) is exercised by CI
> (`.github/workflows/ci.yml`) and must be run on a Docker host before you rely on it.
> The images also assume `backend/requirements.lock`, `backend/alembic*`, `frontend/package-lock.json`
> exist as described in the project contract.

## Quick start

```bash
cp .env.example .env                       # optional: defaults are identical
docker compose up --build                  # postgres, redis, minio, backend, worker, frontend, nginx
docker compose --profile demo run --rm seed   # idempotent demo data (Iceberg tables in MinIO)
bash scripts/smoke-test.sh                 # or: .\scripts\smoke-test.ps1
```

Open <http://localhost:8080>. Login with `OTFLENS_BOOTSTRAP_ADMIN_USER` / `OTFLENS_BOOTSTRAP_ADMIN_PASSWORD`
from `.env` (dev defaults in `.env.example`, **never reuse them**). `docker compose --profile demo up --build`
starts the stack *and* runs the seed once. Requires Docker Compose >= 2.24 (override files use `!reset` / `!override`).

| URL | What |
| --- | --- |
| <http://localhost:8080> | UI (nginx edge proxy) |
| <http://localhost:8080/api/v1/docs> | OpenAPI / Swagger UI |
| <http://localhost:8080/readyz> | readiness (DB + Redis) |
| `/metrics` | **not** exposed at the edge (404); scraped on the internal network |

## Share it with other people (one command)

**No Docker needed:** `.\scripts\share-lan.ps1` runs a separate shared copy (state in `.share\`, fresh random secrets and
database, demo data) on `http://<your LAN IP>:8080`. The backend stays on 127.0.0.1; only the web port is reachable, and the
Windows firewall rule is limited to the local subnet (one Windows approval prompt the first time). It creates read-only
`guest1..3` accounts with random passwords and prints them (also in `.share\credentials.txt`; delete after handing out).
`-Users alice,bob` picks the names, `-Stop` stops it. If someone is locked out: `-Unlock admin`; forgotten password: `-ResetPassword admin`
(prints a new random one). The shared copy locks an account after 10 failed sign-ins for 2 minutes (defaults elsewhere: 5 / 15 min;
`OTFLENS_LOGIN_LOCK_AFTER`, `OTFLENS_LOGIN_LOCK_MINUTES`), and the proxy forwards each device's real address so rate limits and the
audit log are per device. For AI chat set `OTFLENS_LLM_*` and `OTFLENS_LLM_API_KEY` in the shell first.
Verified: login as a guest through the LAN address, diagram, raw metadata, AI chat; viewers get 403 on admin actions.
Not verified: access from a second machine (a corporate network can still block device-to-device traffic).

The Docker route below needs a Docker host:

```powershell
.\scripts\share-docker.ps1                 # real use: no demo data, private-network access off
.\scripts\share-docker.ps1 -Demo           # also loads the bundled demo tables (MinIO), for showing it off
.\scripts\share-docker.ps1 -Port 9000 -HostName otflens.mycompany.local
.\scripts\share-docker.ps1 -DryRun         # only writes .env / .env.share and prints what it would run
.\scripts\share-docker.ps1 -Down           # stop (data volumes are kept)
```

It creates `.env` with **random** secrets (never overwritten if it exists), writes `.env.share` (public URL, CORS,
demo/private-network switches), runs `docker compose up -d --build`, waits for `/readyz`, and prints the URL to
give people (`http://<your LAN IP>:<port>`) and the admin login. People must be able to reach that port: if they
cannot, allow it in the Windows firewall (the script prints the command). Add their accounts under **Administration**.

Optional AI chat: set `OTFLENS_LLM_PROVIDER`, `OTFLENS_LLM_ENDPOINT`, `OTFLENS_LLM_MODEL` and `OTFLENS_LLM_API_KEY`
in your shell before running the script (OpenAI, Gemini's OpenAI-compatible endpoint, ...). The key goes to the container's
environment only. Everyone using the shared copy uses that key's quota, and table metadata is sent to that provider.

Limits to know about: traffic is plain HTTP (put TLS in front before using it beyond a trusted network and set
`OTFLENS_COOKIE_SECURE=true` in `.env.share`); this path has **not been run on a Docker host** (see the status box
above) and the application itself has only been exercised against SQLite, not PostgreSQL/Redis/Celery, so expect to fix
a few first-run issues and report them. Other options: push the images to a registry
(`docker tag otflens/backend:dev <registry>/otflens-backend:1.0 && docker push ...`, same for `frontend`) and
let others run `docker compose pull && up -d` with their own `.env`.

## Architecture

```mermaid
flowchart LR
  user([Browser]) -->|:8080| nginx
  subgraph edge[edge network]
    nginx --> frontend[frontend<br/>nginx-unprivileged :8080]
    nginx -->|/api/ /readyz /healthz| backend[backend<br/>uvicorn :8000]
    worker[worker<br/>celery]
  end
  subgraph data[data network - internal, no outbound]
    postgres[(postgres 16)]
    redis[(redis 7)]
    minio[(minio)]
  end
  backend --> postgres & redis
  worker --> postgres & redis
  backend & worker --> minio
  seed[seed - profile demo] --> postgres & minio
  init[minio-init - one-shot] --> minio
```

`backend` and `worker` sit on both networks (they need outbound access for real cloud storage);
the datastores are only reachable on the internal `data` network.

## Images

| Image | Dockerfile | Notes |
| --- | --- | --- |
| `otflens/backend` (API **and** worker) | `backend/Dockerfile` | multi-stage `python:3.12-slim`; deps from `requirements.lock`, then `pip install --no-deps .`; uid/gid **10001**; `tini` as PID 1; `HEALTHCHECK` on `/healthz`; writable paths only `/tmp` and `/var/cache/otflens` (read-only-rootfs friendly). |
| `otflens/frontend` | `frontend/Dockerfile` | node 20 build, `nginxinc/nginx-unprivileged` runtime (uid 101, port 8080), SPA fallback, immutable asset caching, `/healthz`. |

`backend/docker-entrypoint.sh`:

- runs `alembic upgrade head` before `uvicorn` when `OTFLENS_RUN_MIGRATIONS=true` (only the API container);
- loads `OTFLENS_<NAME>_FILE` secrets (e.g. `OTFLENS_SECRET_KEY_FILE=/run/secrets/secret_key`);
- refuses to start in `production` without `OTFLENS_SECRET_KEY`;
- accepts the shorthand `worker` command, or run Celery explicitly (as compose does).

The image `HEALTHCHECK` targets the API port; compose overrides it for the worker with `celery inspect ping`.

## Compose files

| File | Purpose |
| --- | --- |
| `docker-compose.yml` | Full local stack incl. MinIO demo, health-gated `depends_on`, two networks, named volumes. |
| `docker-compose.dev.yml` | `-f docker-compose.yml -f docker-compose.dev.yml`: bind-mounts `backend/` (uvicorn `--reload`, via `PYTHONPATH`), Vite dev server (HMR, also on `localhost:5173`), publishes postgres/redis/minio/backend on `127.0.0.1`. |
| `docker-compose.prod.yml` | External DB/Redis/object storage, file-based secrets, `read_only`, `cap_drop: ALL`, `no-new-privileges`, CPU/memory limits, `restart: unless-stopped`, pinned image tags, no MinIO/demo. |
| `docker-compose.monitoring.yml` | Prometheus + Grafana + OTel collector (see `docs/MONITORING.md`). |

### Production-style run

```bash
mkdir -p secrets && chmod 700 secrets
openssl rand -hex 32 > secrets/secret_key.txt
# database_url.txt, redis_url.txt, celery_broker_url.txt, bootstrap_admin_password.txt likewise
chmod 0444 secrets/*.txt   # readable by uid 10001; keep the directory itself 0700/root-owned

export OTFLENS_IMAGE_REPO=ghcr.io/your-org/otf-lens OTFLENS_VERSION=1.2.3
export OTFLENS_CORS_ORIGINS='["https://otflens.example.com"]'
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-build
```

Terminate TLS in front of nginx (cloud LB, Traefik) or enable `deploy/nginx/tls.conf.example`
(see `DEPLOYMENT.md`). Docker secrets are bind-mounted files; they are not encrypted at rest on the host.

## nginx edge (`deploy/nginx`)

- gzip, `client_max_body_size 10m`, `server_tokens off`
- security headers (CSP, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`);
  HSTS only in the TLS example. `/api/v1/docs` gets a relaxed CSP because Swagger UI loads assets from a CDN.
- `/api/v1/jobs/{id}/events` (SSE): `proxy_buffering off`, `proxy_cache off`, `gzip off`, 1h read timeout.
- WebSocket upgrade headers on all proxied locations; `X-Request-ID` is propagated (generated when absent).
- `limit_req` (10 req/min, burst 10) on `/api/v1/auth/login`; `/metrics` returns 404 at the edge.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `backend` unhealthy | `docker compose logs backend` - migrations, `OTFLENS_DATABASE_URL`, `/readyz` needs DB **and** Redis. |
| Seed cannot reach MinIO | `OTFLENS_ALLOW_PRIVATE_ENDPOINTS=true` is required for the private MinIO address (set in the base compose file, demo only). |
| `!reset` / `!override` errors | Upgrade Docker Compose to >= 2.24. |
| SSE stream stalls | Something in front of nginx buffers; disable buffering there too. |
| Permission denied on `/var/cache/otflens` | Named volume ownership: container runs as uid 10001; with bind mounts `chown 10001`. |
