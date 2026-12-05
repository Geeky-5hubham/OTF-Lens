# Testing

## Backend (`backend/tests`, pytest)
```bash
cd backend
pip install -e .[dev]
pytest                    # ~113 tests, ~180 s
ruff check otflens tests
mypy otflens
```
| File | What it proves |
|------|----------------|
| `test_iceberg_core.py` | V1/V2/V3 parsing, snapshots, manifests, partition & schema evolution, refs, position/equality deletes, deletion vectors, missing manifest, Hadoop-style `version-hint`, tree, pagination |
| `test_pyiceberg_compat.py` | fixtures are **spec-compliant**: PyIceberg plans and reads them (V1, V2) |
| `test_storage_tree.py` | live / historical / orphan / missing / outside-location classification, metadata-only mode, lazy tree + filters |
| `test_diagnostics_diff.py` | diagnostics on healthy and broken tables, health score, snapshot/metadata diffs, table comparison |
| `test_planners.py` | Murmur3 vectors, scan pruning (identity/day/bucket + bounds), retention semantics, compaction, delete impact |
| `test_readers_security.py` | Parquet/Puffin/DV decoding (CRC), traversal & prefix-boundary attacks, secret redaction/refs, SSRF |
| `test_catalogs_extensions.py` | filesystem catalog, REST catalog (HTTP-mocked), Glue (moto, incl. Delta discovery), S3 (moto server), Hudi contract mapping |
| `test_delta.py`, `test_delta_api.py` | Delta log reader, checkpoints, deletion vectors, services, planners, diagnostics, SQL and HTTP routes; needs the `deltalake` dev dependency (delta-rs writes the fixture tables and is the reference reader) |
| `test_services_auth.py` | password policy/lockout/sessions, RBAC, LDAP (mock directory), OIDC (signed tokens), alerts + retries, compat rules, SQL/DDL generation |
| `test_api.py` | full HTTP flow through real routes on generated demo data: login -> browse -> open -> metadata -> files -> readers -> diagnostics job + SSE -> diff -> planners -> Teradata -> reports/exports -> admin |
| `test_cli.py` | every CLI command incl. CI exit codes |
| `test_assistant.py` | file-tree levels/pagination/snapshot selection; architecture-diagram graph (shared manifests, missing previous metadata file, snapshot ordinals); rule-based assistant (ids, tags, first/latest/since, selected snapshot, schema/partitions/writers/health/orphans/small files/deletes/SQL); LLM agent with a scripted model (tool loop, tool errors/unknown tools, step limit, fallback to rules), Bedrock request/response/error mapping, OpenAI-compatible round trip, fallback, SSRF |

Fixtures are **generated** (`otflens/demo/fixtures.py`): real Parquet, Avro manifests/manifest lists, metadata.json, Puffin deletion vectors; failure scenarios are explicit helpers (`add_orphan`, `remove_physical`).

## Frontend (`frontend/`)
`npm run lint && npm run typecheck && npm test && npm run build`; Playwright specs in `frontend/e2e` (`npm run test:e2e`) need the backend running in demo mode - see `frontend/README.md`.

## Integration / E2E (compose)
`docker compose up --build`, `docker compose --profile demo run --rm seed`, then `scripts/smoke-test.sh` (login, connections, demo tables) - run automatically by the `integration` job in `.github/workflows/ci.yml`. **Not executed on the authoring machine (no Docker).**

## Not covered yet
Performance tests with millions of files, automated accessibility audits (axe) and a live MinIO+REST-catalog end-to-end run are documented in `HANDOFF.md` as remaining work.
