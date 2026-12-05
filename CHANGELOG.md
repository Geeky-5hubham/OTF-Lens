# Changelog

## Unreleased
### Added
* Data rows viewer for Iceberg and Delta data files: paged table with column picker, exact-value filters and CSV export of the shown page. Delta rows (`GET /api/v1/delta/{ref}/files/rows`) use logical column names, include partition values and hide rows removed by deletion vectors unless `include_deleted=true` (then flagged).
* Single-container hosting: root `Dockerfile` (web UI served by the API via `OTFLENS_FRONTEND_DIST`), Google Cloud Run + Neon guide ([docs/DEPLOY_CLOUD_RUN.md](docs/DEPLOY_CLOUD_RUN.md)) and the `Cloud Run image` workflow (build + Postgres smoke test).
* `postgres://` / `postgresql://` database URLs (as issued by hosted Postgres providers) are mapped to the psycopg 3 driver.
### Security
* Non-admin users can no longer reference, list or overwrite other users' stored `secret://` values.
* `OTFLENS_ALLOW_SERVER_SECRET_REFS=false` (set in the all-in-one image) limits `env://` / `local://` references in connections to administrators.

## 0.1.0 - initial release
### Added
* Iceberg V1/V2/V3 metadata engine: metadata.json, manifest lists, manifests, entries, bounds decoding, deletion vectors, Puffin, Parquet reader, delete-file readers.
* On-disk file index for large tables; file explorer, grouping, lineage, history.
* Metadata/storage/comparison trees with orphan, missing, historical, outside-location classification.
* 24 diagnostics with transparent, configurable health scoring; analytics; snapshot/metadata/table diffs; schema evolution timeline.
* Scan, retention, compaction and delete-impact planners (simulations).
* Teradata compatibility rules (versioned, administrator-editable, no invented claims), SQL generator (Spark/Trino/Teradata), DDL preview generator.
* Connections (REST, Glue, filesystem, path-only; S3/MinIO/local), secret references, SSRF and path-traversal protection, five-stage connection diagnostics.
* RBAC, local/LDAP/OIDC authentication, audit log, alerts (Slack/Teams/webhook), reports (HTML/PDF), exports, golden fixtures, CLI, REST API.
* Demo Mode: generated V1/V2/V3 tables plus failure scenarios.
* React frontend, Docker/Compose, Kubernetes, Helm, Terraform, GitHub Actions, monitoring assets.
* Hudi extension contract with fixtures (contract-only).
* Delta Lake explorer (read-only): transaction log with checkpoints, deletion vectors, comparisons, diagnostics, what-if planners, Glue discovery, Spark/Trino and unverified Teradata SQL templates. Iceberg-only features return a clear "not available for delta tables" error.
### Known gaps
See [HANDOFF.md](HANDOFF.md).
