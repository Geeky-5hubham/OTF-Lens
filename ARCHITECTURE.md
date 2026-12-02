# Architecture

OTF Lens is a **modular monolith**: one FastAPI application, one Celery worker image (same code), PostgreSQL for state, Redis for cache/broker, object storage for the tables being inspected.

```mermaid
flowchart LR
  UI[React SPA] -->|/api/v1 + SSE| API
  CLI[otflens CLI] --> SVC
  subgraph Backend [otflens package]
    API[FastAPI routes] --> SVC[Services: diagnostics, planners, diff, analytics, reports, teradata, sqlgen]
    SVC --> FMT[Format plugins: Iceberg, Delta*, Hudi*]
    SVC --> IDX[(Per-table SQLite file index)]
    FMT --> STG[AuthorizedStorage]
    SVC --> CAT[Catalog plugins: REST, Glue, Filesystem]
    API --> DB[(PostgreSQL / SQLite)]
    API --> JOBS[Jobs: thread pool or Celery]
  end
  STG --> S3[(S3 / MinIO / local)]
  CAT --> EXT[REST catalog / AWS Glue]
  JOBS --> REDIS[(Redis)]
```
\* contract-only

## Layers and rules
| Layer | Package | Rule |
|-------|---------|------|
| Domain | `otflens.domain` | Pydantic models shared by everything (Table, Version, Schema, Field, PartitionSpec, SortOrder, Ref, FileRef, MetadataNode, Catalog, StorageLocation, DiagnosticFinding, ConnectionProfile, Investigation, SnapshotDiff, FileStatistics, TableCapabilities). Iceberg objects never leave the Iceberg plugin. |
| Plugins | `otflens.plugins`, `formats`, `catalogs`, `readers`, `storage` | Contracts in `plugins/base.py`; a registry wires built-ins (`plugins/bootstrap.py`). |
| Services | `otflens.services` | Pure functions over a table handle + file index. No HTTP types. Used by API, jobs and CLI alike. |
| API | `otflens.api` | Thin routes, RBAC (`perm()`), audit, pagination, standardized errors. |
| Infrastructure | `db`, `cache`, `observability`, `secure` | SQLAlchemy, Redis/in-memory cache, Prometheus + JSON logs, secret refs/redaction/SSRF. |

## Key design decisions
1. **Manifests are parsed directly** (fastavro + the spec), not through PyIceberg, so V1/V2/V3 (deletion vectors, row lineage, default values) and *broken* tables can be inspected without a full read path. PyIceberg is used for REST/Glue catalog clients and as a conformance oracle in tests.
2. **File index.** Tables can have millions of files. For each immutable metadata file OTF Lens streams every manifest once (bounded thread pool) into a SQLite database (`entries`, `manifests`, `manifest_snapshots`, later `paths`). File explorer, analytics, diagnostics, planners, diffs and storage trees are SQL over this index with pagination - no file list is held in memory. The index key is the metadata file location, which is immutable, so invalidation is automatic when a newer metadata file appears. Manifests that are missing/unreadable are *recorded* (status `missing|unreadable`) and surfaced by diagnostics instead of aborting.
3. **Authorization at one choke point.** All storage access goes through `AuthorizedStorage` (`storage/paths.py` normalises URIs, rejects traversal/encoded traversal/control chars, enforces segment-boundary prefix matching). A table handle is *scoped* to its own location (`table_service.scope_to_table`) so a warehouse-wide prefix never exposes sibling tables.
4. **Orphan semantics.** A path is an orphan only if no metadata structure references it (entries of any retained snapshot, manifests, manifest lists, metadata log, statistics). Files only referenced by older snapshots are `historical`. Recent unreferenced files (grace period, default 72h) are not reported.
5. **Honest scoring.** Diagnostics emit `PASS | FAIL | NOT_APPLICABLE | SKIPPED`; only PASS/FAIL count. Score = 100 - penalty per failed diagnostic (worst severity), per dimension (metadata/layout/delete/statistics), weighted mean overall. Penalties and weights are configurable and returned with every report.
6. **Compatibility facts are data.** Teradata rules, SQL templates and DDL templates are YAML documents with a schema check (a claim other than `unknown` needs a `source`/`confirmed_by`); admins override them at runtime in the DB.
7. **Jobs.** Long operations (diagnostics, storage scan, reports, ZIP export, index build) are jobs with progress, cancellation and SSE. `OTFLENS_JOBS_MODE=inline` uses a thread pool; `celery` publishes to Redis and a worker process executes the same handlers.

## Data model (PostgreSQL)
users, sessions (revocable JWT ids), secrets (Fernet encrypted), connections (catalog and storage config separated; only secret *references* stored), investigations, saved_filters, favorites, recent_tables, audit_logs, settings, config_documents, retention_rule_sets, alert_channels/rules/deliveries, jobs, diagnostic_runs, golden_fixtures. Alembic migration `0001`.

## Metadata model mapping
| Domain | Iceberg | Delta (contract) | Hudi (contract) |
|--------|---------|------------------|-----------------|
| Version | snapshot | commit (`_delta_log/N.json`) | completed instant |
| FileRef | manifest entry data/delete file, DV | add/remove action | partitionToWriteStats |
| Schema/Field | schemas[] with stable field ids | schemaString (+column-mapping ids if present, otherwise positional) | n/a (properties only) |
| PartitionSpec | partition-specs[] | partitionColumns (identity) | partition fields property |

See [docs/PLUGINS.md](docs/PLUGINS.md) for extending formats, catalogs, storage, readers and diagnostics.
