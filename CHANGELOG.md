# Changelog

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
* Delta Lake and Hudi extension contracts with fixtures (contract-only).
### Known gaps
See [HANDOFF.md](HANDOFF.md).
