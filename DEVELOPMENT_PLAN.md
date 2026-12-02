# Development plan

Phases follow the product brief. Status is maintained in [FEATURE_MATRIX.md](FEATURE_MATRIX.md); verification evidence in [HANDOFF.md](HANDOFF.md).

| Phase | Scope | State |
|-------|-------|-------|
| 1 Foundation | repo, domain model, plugin registry, config, DB models + Alembic, Docker Compose, auth foundations, design system | done |
| 2 Iceberg core | format plugin V1-V3, REST/Glue/filesystem catalogs, S3/MinIO/local storage, connections, metadata parsing, snapshot/manifest explorers, raw viewer | done (REST/Glue verified against mocks, not live services) |
| 3 Storage & files | physical trees, comparison, orphan/missing, file explorer, history, Parquet/Puffin/delete readers | done |
| 4 Analysis | diffs, schema evolution, comparisons, diagnostics, health score, analytics, freshness | done |
| 5 Intelligence | scan/retention/compaction/delete planners, Teradata checker, SQL + DDL generators | done (Teradata statuses intentionally `unknown` until confirmed) |
| 6 Enterprise | investigations, reports, exports, API, CLI, golden, alerts, RBAC, LDAP/OIDC, audit, admin | done (LDAP/OIDC verified with mocks) |
| 7 Deployment | Dockerfiles, nginx, K8s, Helm, Terraform, CI/CD, monitoring | written, **not executed** (no Docker/Helm/Terraform on the authoring machine) |
| 8 Quality | integration/E2E/perf/a11y tests, docs, demo | backend integration via HTTP done; compose E2E, perf and a11y pending |

## Implementation order used
1. Spec-compliant fixture generator (validated against PyIceberg) -> 2. metadata/manifest engine + index -> 3. storage trees -> 4. diagnostics/diffs -> 5. planners -> 6. API/auth/jobs -> 7. CLI/reports -> 8. frontend + deployment (parallel work) -> 9. documentation and verification.
