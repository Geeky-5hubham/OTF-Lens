# Handoff

_Saved 2026-11-27 (session paused). Nothing below is represented as complete unless it says **verified**._

## State at pause
| Area | State | Evidence |
|------|-------|----------|
| Backend (`backend/`) | complete for the scope in FEATURE_MATRIX | **verified**: `pytest` 94 passed (~90 s), `ruff check` clean, `mypy otflens` clean |
| Demo data | **verified** | `python -m otflens.demo.seed` generates 5 Iceberg tables (V1/V2/V3, deletes, DVs, orphan/missing scenarios) and verifies they load |
| Scale check | **verified** | 100k manifest entries indexed in ~10 s; filtered page 0.2 s; scan plan 1.3 s; diagnostics 2.7 s (extrapolated, not measured, for 1M+) |
| Frontend (`frontend/`) | built by a background agent that later failed on a network error; I verified the result myself | **verified**: `typecheck`, `lint`, `build` pass; `npm test` 18 passed (tests added after the agent died); Vite dev server + login through its `/api` proxy against a freshly seeded demo backend worked. **Not done**: browser-level UI check (browser tools were unavailable), Playwright run, React component tests |
| Deployment (`deploy/`, compose, workflows, scripts, *.md) | written by infra agent | **verified only**: `python deploy/validate.py` (YAML/structure). **NOT verified**: image builds, `docker compose up`, `helm lint/template`, `kubectl kustomize`, `terraform validate`, nginx -t, workflows, Trivy |
| Docs | README, ARCHITECTURE, DEVELOPMENT_PLAN, API, SECURITY, TESTING, CONTRIBUTING, TROUBLESHOOTING, CHANGELOG, docs/PLUGINS done; infra agent wrote DEPLOYMENT/DOCKER/KUBERNETES/HELM/TERRAFORM/docs/MONITORING | **FEATURE_MATRIX.md still to write** (after frontend result) |

## Update 2026-12-01 (later): File Tree + Table assistant
* **File Tree page** (`/t/:ref/file-tree`, backend `services/file_tree.py`, `GET /file-tree`): metadata.json -> manifest list -> manifests -> data/delete files; lazy, 100 per page, follows the snapshot picker, details panel with decoded Avro and the Parquet/Puffin/delete inspectors.
* **Table assistant** (floating "Ask about this table" panel, `services/assistant.py`, `POST /assistant`): rule-based intent routing over real services (snapshot diff incl. ids/tags/first/latest/since, health, orphans, small files, deletes, schema, partitions, writers, retention, size, SQL). Optional OpenAI-compatible LLM phrasing via `OTFLENS_LLM_ENDPOINT/MODEL/API_KEY_REF` (off by default; sends redacted facts to that endpoint; verified against a mock only). It is not a general-purpose chatbot.
* Verified: backend 105 tests, ruff, mypy; frontend lint/typecheck/build and 24 vitest tests; both features exercised in the live UI against the demo data (login via the Vite proxy works).
* Tooling note: in the shared embedded browser, synthetic clicks/Enter did not submit the login form (a browser-tool limitation); `form.requestSubmit()` works and the app itself is fine.
* Not done: Playwright specs for the new features, a way to jump from the Files table to a file's position in the File Tree. (compose passthrough of `OTFLENS_LLM_*` is now done.)

## Update 2026-12-01 (later still): architecture diagram + LLM agent (AWS Bedrock)
* **File diagram** (File Tree page, default tab "Diagram"; `file_tree.layout_graph`, `GET /file-tree/diagram`, `frontend/src/features/fileDiagram/`): catalog pointer -> metadata files (current + previous versions, with snapshot circles s0, s1, ...) -> manifest lists -> manifests (shared ones have several incoming arrows) -> data-file stacks, inside dashed "metadata layer" / "data layer" bands like the architecture picture. Click a box or circle to highlight its connected path and see details/decoded Avro; the snapshot picker also highlights. A previous metadata file missing in storage is drawn dashed red. Bounded (12 snapshots / 5 metadata versions / 30 manifests) with a visible notice when truncated. The "Tree" tab keeps the full lazy tree.
* **LLM chatbot** (`services/llm.py`, `services/assistant_agent.py`): tool-calling agent over **AWS Bedrock Converse** (or an OpenAI-compatible server) with 16 read-only tools; the chat shows "Looked at: <tools>" and an `AI · bedrock · <model>` badge; falls back to the rule-based answer with a notice on any model error. Setup and permissions: see API.md "Table assistant". `POST /api/v1/admin/assistant/test` checks credentials/model. compose now passes the `OTFLENS_LLM_*` and `AWS_*` variables.
* Verified: backend 113 tests, ruff, mypy; frontend lint/typecheck/build, 32 vitest tests (layout + highlight + ChatPanel). **Live LLM check done against Google Gemini** (`gemini-3.1-flash-lite` via the OpenAI-compatible endpoint): admin test OK, and a two-part question used `diff_snapshots` + `run_diagnostics` and produced a grounded answer. **Still NOT verified against real AWS Bedrock** (the supplied IAM user lacks `bedrock:InvokeModel`) **or OpenAI** (account had no credits).

## Update 2026-12-01 (sharing)
* `scripts/share-lan.ps1` shares a separate copy (`.share\`, own DB/secrets, demo data) on the LAN at port 8080 without Docker; `scripts/share-docker.ps1` + DOCKER.md do the same with Docker (**not run**: no Docker host). Metadata-log/snapshot-log nodes now open (`/raw` handlers added). Currently running: shared copy on :8080 (backend :8001, loopback), dev copy on :5173/:8000. Not verified: access from a second machine.

## Resume checklist (in order)
1. (done 2026-12-01) frontend agent status checked, gates re-run, leftover servers stopped, FEATURE_MATRIX.md and frontend/README.md written.
2. Open the UI in a real browser against the demo backend (commands below) and click through every section; fix defects. Run `npx playwright install chromium; npm run test:e2e`.
3. Add React component tests (tree keyboard nav, diagnostics rendering, Teradata `unknown` banner, report job flow).
4. Run the deployment steps that could not run here (Docker build/compose, helm lint/template, terraform validate, CI workflows).
5. Regenerate `docs/openapi.json` if routes change; build a runtime-only `backend/requirements.lock` before building images (the current one includes dev tools).
6. Replace placeholder image names (`your-org/otf-lens`, `OWNER` label) in deploy files.

## Run locally (no Docker)
```powershell
cd "c:\Users\ss255379\Downloads\OTF Lens"
$env:OTFLENS_DEMO_MODE="true"; $env:OTFLENS_DEMO_WAREHOUSE="$PWD\.demo-test\wh"
$env:OTFLENS_DATABASE_URL="sqlite:///$PWD/.demo-test/app.db"; $env:OTFLENS_CACHE_DIR="$PWD\.demo-test\cache"
$env:OTFLENS_BOOTSTRAP_ADMIN_PASSWORD="admin-dev-pass-1"; $env:OTFLENS_SECRET_KEY="x"*40
.\.venv\Scripts\python -m otflens.demo.seed --force
.\.venv\Scripts\uvicorn otflens.api.app:app --port 8000 --app-dir backend
cd frontend; npm.cmd run dev        # PowerShell blocks npm.ps1: use npm.cmd
```
Python venv is `.venv` (Python 3.14, packages installed editable from `backend/`). `.demo-test/` and `.demo-fe/` are scratch dirs and can be deleted.

## Implemented (verified by tests)
Iceberg V1/V2/V3 parsing; manifests/entries/bounds; file index; metadata/storage/comparison trees; orphan/missing/historical/outside classification; Parquet/Puffin/position-/equality-delete/deletion-vector readers; snapshot/metadata/table diffs; schema evolution; 24 diagnostics + configurable health score; analytics; scan/retention/compaction/delete-impact planners; Teradata compat (rules are data, all real releases `unknown`), SQL generator, DDL preview; connections + secret refs + SSRF + path restrictions; RBAC, local auth, LDAP (mock), OIDC (mock); audit; admin settings/config documents; alerts with retry; reports (HTML/PDF), exports, golden; CLI; REST API with SSE jobs; Alembic migration 0001; Delta/Hudi contract plugins (contract-only).

## Partial / not verified / blocked
* REST and Glue catalogs verified against HTTP/moto mocks only - never against a live catalog. S3 verified against moto server, not real AWS/MinIO.
* LDAP/OIDC verified against mocks only.
* **Teradata:** no release-specific support claims exist; DDL and Teradata SQL templates are marked unverified. An administrator must fill `teradata_compat` rules with sources.
* Hudi: metadata mapping only; cannot be opened via API (by design). Delta: supported, but only verified against delta-rs-written tables and hand-built logs (see FEATURE_MATRIX row 27).
* Celery mode + Kubernetes: derived per-table index is node-local; storage_scan/index_build run in the API pod and ingress uses cookie affinity. A shared RWX cache or sticky routing is required for multi-replica correctness. Untested in a cluster.
* Unimplemented/pending: compose E2E run, Playwright run, performance tests at 1M+ files, accessibility audit, OpenTelemetry wiring beyond config assets (metrics/logging are implemented), Terraform/Helm execution, workflow execution, ORC/ADLS/GCS/Unity/Hive/Nessie/JDBC (extension points only), Iceberg views, in-place `Puffin` footer compression (reported as unsupported).
* `backend/requirements.lock` contains dev tooling.

## Key files
`backend/otflens/`: `formats/iceberg/{plugin,manifests,index,metadata}.py` (engine), `services/{diagnostics,planners,storage_tree,diff,analytics,teradata,sqlgen,reports,exports,alerts,jobs}.py`, `api/routes/*.py`, `demo/{fixtures,seed}.py`, `data/*.yaml` (rules/templates), `cli.py`, `worker.py`. Tests in `backend/tests/`.
