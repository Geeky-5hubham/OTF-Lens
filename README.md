# OTF Lens

**Open Table Format metadata explorer, analyzer, troubleshooting and observability platform.**
Apache Iceberg (V1, V2, V3) and Delta Lake (read-only explorer) are supported; Apache Hudi is an extension *contract* (see [FEATURE_MATRIX.md](FEATURE_MATRIX.md)).

OTF Lens answers questions such as *what is physically inside this table, which manifests/files does a snapshot use, what changed between two snapshots, why is storage growing, are there orphan or missing files, how many files could a predicate skip, what would snapshot expiration free* - always from the table's **actual metadata**, never from placeholders. It is **read-only**: it never rewrites, expires or deletes anything.

## Quick start (local demo, no cloud credentials)

```bash
cp .env.example .env                 # dev-only credentials
docker compose up --build            # postgres, redis, minio, backend, worker, frontend, nginx
docker compose --profile demo run --rm seed   # generate demo Iceberg tables in MinIO + demo connection
# open http://localhost:8080   (user: admin, password from .env: OTFLENS_BOOTSTRAP_ADMIN_PASSWORD)
```

No Docker? Run everything natively (this is how the project was developed and tested):

```powershell
python -m venv .venv ; .\.venv\Scripts\pip install -e backend[dev]
$env:OTFLENS_DEMO_MODE="true"; $env:OTFLENS_DEMO_WAREHOUSE="$PWD\demo-warehouse"
$env:OTFLENS_BOOTSTRAP_ADMIN_PASSWORD="admin-dev-pass-1"; $env:OTFLENS_SECRET_KEY="<random 40+ chars>"
.\.venv\Scripts\python -m otflens.demo.seed          # real V1/V2/V3 Iceberg tables + failure scenarios
.\.venv\Scripts\uvicorn otflens.api.app:app --port 8000 --app-dir backend
cd frontend ; npm install ; npm run dev                # http://localhost:5173 (proxies /api)
```

CLI (same services as the UI): `otflens connection test -c "OTF Lens Demo (sample data)"`, `otflens table inspect sales.orders -c ...`, `otflens diagnostics run ... --fail-on high`, `otflens report export ... -o report.html`. See [API.md](API.md).

**Host it for your team (always on, auto-deploys from GitHub):** Google Cloud Run + Neon Postgres using the
all-in-one [`Dockerfile`](Dockerfile) - step by step in [docs/DEPLOY_CLOUD_RUN.md](docs/DEPLOY_CLOUD_RUN.md).

## What is inside

| Area | Highlights |
|------|------------|
| Metadata explorer | Switch between **Table structure** (logical and storage trees), **File lineage** (metadata file -> manifest list -> manifests -> data/delete files), and **Diagram**; includes decoded Avro and raw JSON viewer |
| Assistant | chat panel on every table: *what changed between these two snapshots?*, health, orphans, schema, writers, retention, SQL - answers computed from real metadata (optional LLM phrasing, off by default) |
| Storage explorer | metadata-driven / storage-driven / comparison trees, orphan + missing + outside-location detection, treemap/sunburst |
| File explorer | millions of entries via an on-disk SQLite index, server-side filters/sort/group, lineage, Parquet/Puffin/delete-file/deletion-vector readers; **Data rows** tab shows a data file's contents as a paged table (column picker, exact-value filters, CSV export of the page) |
| Analysis | snapshot & metadata diffs, schema evolution by field id, table comparison, 24 diagnostics, transparent health score, analytics |
| What-if | scan planning, snapshot retention, compaction, delete impact (all simulations) |
| Teradata | versioned compatibility rules (no invented claims), SQL generator (Spark/Trino/Teradata), DDL preview generator |
| Delta Lake | **Delta Explorer** for tables in Glue or at a storage path: commit history, schema evolution, files, **data rows of any data file** (logical column names, partition values, deletion-vector rows hidden or flagged, paging, filters, CSV), deletion vectors, version comparison, analytics, storage check, 15 diagnostics, OPTIMIZE / VACUUM / scan / DELETE what-if planners, Spark, Trino and unverified Teradata SQL templates. Enter a DATALAKE name in the Teradata SQL tab to generate current-table and version-based time-travel examples, or leave it blank for a placeholder. Teradata support varies by release; timestamp-based Delta time travel is not offered. Limits: no v2 checkpoints or catalog-managed tables; assistant, reports and golden baselines are Iceberg-only (see [FEATURE_MATRIX.md](FEATURE_MATRIX.md)) |

The Delta overview displays `delta.checkpointInterval` when explicitly present in table metadata. If absent, the writer's effective interval is unknown; an explicit value does not guarantee that a given writer honors it.

The Delta deletion-vector tab can inspect up to 4 KiB of vector bytes and preview up to 50 deleted row values from the associated physical Parquet file on demand. Row previews expose deleted data and follow the same table-read access as existing Parquet previews. The configured row limit, a scan limit and a 1 MiB row-output limit also apply; incomplete previews are marked. Binary column values are shortened to 64 bytes and field names inside collections may remain physical names.
| Enterprise | RBAC, local/LDAP/OIDC auth, audit log, secret references, SSRF + path-traversal protection, alerts (Slack/Teams/webhook), reports (HTML/PDF), exports, golden fixtures |
| Ops | Docker/Compose, Kubernetes, Helm, Terraform, GitHub Actions, Prometheus/Grafana/OpenTelemetry |

For Iceberg metadata history, select a file in the **Table structure** metadata versions list to display its JSON, or select a metadata file in **Diagram** and choose **Show decoded content**. Historical files referenced by the metadata log may have been removed by retention or may be unreadable; OTF Lens cannot recover missing files.

**Investigations and reports:** Save an investigation from the table header to return to a particular table,
snapshot, view and notes later. Shared investigations do not grant access to private connections.
Reports are downloaded HTML/PDF summaries, while exports provide metadata files and golden baselines.
On HTTP or when clipboard access is blocked, copy controls offer a manual-copy dialog; HTTPS is recommended.
For Teradata queries, enter the actual name created by `CREATE DATALAKE`. Snapshot ID and timestamp templates
and snapshot, manifest, history and partition metadata templates are based on the supplied Teradata
20.00.33.62 parser grammar and function definitions, not a runtime test. Confirm release support, timestamp
interpretation, and unverified syntax before execution; unsupported or unconfirmed queries are not generated.

## Documentation
[ARCHITECTURE.md](ARCHITECTURE.md) · [DEVELOPMENT_PLAN.md](DEVELOPMENT_PLAN.md) · [FEATURE_MATRIX.md](FEATURE_MATRIX.md) · [API.md](API.md) · [SECURITY.md](SECURITY.md) · [TESTING.md](TESTING.md) · [DEPLOYMENT.md](DEPLOYMENT.md) · [DOCKER.md](DOCKER.md) · [KUBERNETES.md](KUBERNETES.md) · [HELM.md](HELM.md) · [TERRAFORM.md](TERRAFORM.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [TROUBLESHOOTING.md](TROUBLESHOOTING.md) · [CHANGELOG.md](CHANGELOG.md) · [HANDOFF.md](HANDOFF.md) · [docs/PLUGINS.md](docs/PLUGINS.md) · [docs/MONITORING.md](docs/MONITORING.md)

## Honest status
Read [HANDOFF.md](HANDOFF.md) for exactly what was verified (backend: 234 automated tests, ruff + mypy clean) and what was **not** (Docker/Helm/Terraform could not be executed on the authoring machine; Hudi is contract-only; Delta was verified against tables written by delta-rs and hand-built logs, not against a live Glue/S3 Delta table; Teradata release compatibility is intentionally `unknown` until an administrator records verified rules).
