# Feature matrix

Legend: **V** verified by automated tests (backend: 94 pytest; frontend: 18 vitest + build) · **I** implemented, not covered by an automated test of that specific behaviour · **P** partial · **B** blocked / not verifiable here · **X** not implemented

| # | Feature | Status | Notes |
|---|---------|:-----:|-------|
| 1 | Iceberg V1/V2/V3 metadata, manifests, entries, bounds, nulls/NaN | V | PyIceberg reads generated V1/V2 fixtures |
| 2 | Deletion vectors (bitmap decode, CRC, data-file association) | V | |
| 3 | Position / equality delete readers | V | |
| 4 | Parquet footer + bounded row sampling/filters/count | V | |
| 5 | Puffin reader | V | footer compression reported as unsupported |
| 6 | Logical metadata tree, raw/decoded Avro viewer | V | UI: I |
| 7 | Snapshot explorer, manifest explorer, commit graph | V (API) / I (UI) | |
| 8 | Storage trees: metadata / storage / compare; orphan, missing, historical, outside | V | treemap/sunburst UI: I |
| 9 | File explorer: filters, grouping, history, lineage, saved filters, CSV | V (API) | UI: I |
| 10 | Snapshot / metadata / table diffs; schema evolution; partition history | V | |
| 11 | 24 diagnostics + transparent configurable health score | V | |
| 12 | Analytics (histogram, heatmap data, growth, commits, writers, bursts) | V (API) | charts: I |
| 13 | Freshness banner + refresh + cache invalidation | V | metadata-identity keys; Redis path I |
| 14 | Scan planner, retention planner (+rule sets), compaction, delete impact | V | all simulations |
| 15 | Teradata compatibility (versioned rules), SQL generator, DDL preview | V | **all real Teradata releases `unknown` by design**; DDL/Teradata SQL templates unverified |
| 16 | Connections (REST, Glue, filesystem, path; S3/MinIO/local), 5-stage test | V (mocks) | REST/Glue/S3 verified against mocks/moto, **B**: live services |
| 17 | Secret refs (env/secret/local), redaction, SSRF, path-traversal protection | V | |
| 18 | RBAC, local auth, lockout, sessions, CSRF | V | |
| 19 | LDAP, OIDC | V (mocks) | **B**: real IdP |
| 20 | Audit log, admin settings, runtime config documents | V | |
| 21 | Investigations, saved filters, favorites, recents | V (API) | |
| 22 | Reports HTML/PDF, ZIP/CSV/JSON exports, golden fixtures | V | |
| 23 | Alerts Slack/Teams/webhook with retries and delivery log | V | **B**: real webhooks |
| 24 | REST API (OpenAPI, pagination, errors, rate limit), CLI, SSE jobs, Celery worker | V (inline jobs) | Celery path: I (not run against Redis) |
| 25 | Demo Mode (generated tables + failure scenarios) | V | |
| 26 | Frontend app (all 17 sections) | P | builds and lints clean; served via Vite and login through the proxy verified; page-level UI behaviour not browser-tested |
| 27 | **Delta Lake** explorer: JSON commits + classic (single/multipart) checkpoints, deletion vectors (file `u`/`p` and inline `i`, CRC/size/cardinality checks), tombstones, schema + partition evolution, column mapping, version comparison, analytics, storage comparison, 15 diagnostics, scan/OPTIMIZE/VACUUM/DELETE planners, Spark/Trino and Teradata SQL templates | V (delta-rs-written tables; file lists at every version and row totals cross-checked with delta-rs; hand-built logs for edge cases) | Teradata SQL examples are unverified and require a DATALAKE name; version time travel depends on release support and historical file availability. **X**: v2 checkpoints, catalog-managed tables, `stats_parsed`-only checkpoints, row preview, assistant, reports, golden baselines. Delta files whose deletion vectors delta-rs cannot write were hand-crafted |
| 27b | Hudi | P | contract-only: metadata mapping + fixtures; cannot be opened via API |
| 28 | ADLS, GCS, ORC, Unity/Hive/Nessie/JDBC, Iceberg views | X | extension points only |
| 29 | Dockerfiles, Compose (3 files), nginx | B | written, not built/run (no Docker here) |
| 30 | Kubernetes, Helm, Terraform | B | written; static structure checks only |
| 31 | GitHub Actions CI/CD | B | YAML-checked only |
| 32 | Prometheus metrics + JSON logs + correlation ids | V | OpenTelemetry/Grafana assets: written, not run |
| 33 | **File tree** (metadata.json → manifest list → manifests → data/delete files, lazy, per-snapshot, details + decoded Avro) | V (API + service) / V (UI, checked live in a browser) | |
| 33b | **File diagram** (architecture-style layered graph: catalog → metadata files + snapshot circles → manifest lists → manifests → data stacks; shared manifests, missing metadata files, path highlight) | V (service/API tests, layout + highlight unit tests) / see HANDOFF for live check | bounded to 12 snapshots / 5 metadata versions / 30 manifests; data format sampled from each manifest's first entry |
| 34 | **Table assistant** (rule-based Q&A; opt-in tool-calling LLM agent over AWS Bedrock or an OpenAI-compatible server, 16 read-only tools) | V (rules: service/API/UI tests; agent: fake-client tests incl. tool loop, errors, redaction) / **U against real Bedrock** | needs Bedrock model access + `bedrock:InvokeModel`; sends redacted table metadata to the model service |
| 35 | Performance at 1M+ files, accessibility audit, Playwright run | X | 100k files measured (index ~10 s) |
