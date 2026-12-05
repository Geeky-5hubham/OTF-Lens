# API

Interactive docs: `/api/v1/docs` (Swagger UI), `/api/v1/redoc`, raw spec `/api/v1/openapi.json` (a snapshot is kept in [docs/openapi.json](docs/openapi.json)). All routes are versioned under `/api/v1`.

## Conventions
* **Auth** - `POST /api/v1/auth/login` returns `{access_token}` and sets an HttpOnly cookie. Programmatic clients send `Authorization: Bearer <token>`. Cookie-authenticated mutating requests must send `X-Requested-With: otflens` (CSRF defence).
* **Table references** - `table_ref` is opaque (`<connection id>~<base64url(identifier)>`) and is returned by `POST /tables/open` and the catalog listing. It is stable, so it is used in permalinks.
* **Pagination** - `offset` / `limit` (bounded by *max page size* setting) and an envelope `{items,total,offset,limit}`; tree endpoints use `node/offset/limit`.
* **Filtering / sorting** - e.g. `/files?content_type=data&partition=region=EU&min_size=..&sort=size&desc=true&group_by=partition`.
* **Errors** - always `{"error": {"code","message","hint","details","correlation_id"}}`; correlation id equals the `X-Request-ID` response header.
* **Rate limiting** - per-token sliding window (`OTFLENS_RATE_LIMIT_PER_MINUTE`), stricter for login; HTTP 429 with a hint.
* **Jobs** - `POST` returns `{job_id}`; `GET /jobs/{id}`; `GET /jobs/{id}/events` is Server-Sent Events (`event: progress`); `POST /jobs/{id}/cancel`.

## Endpoint map
| Area | Endpoints |
|------|-----------|
| System | `GET /healthz`, `/readyz`, `/metrics`, `/api/v1/capabilities`, `/api/v1/guides[/{name}]` |
| Auth & users | `auth/config`, `auth/login`, `auth/logout`, `auth/me`, `auth/oidc/login|callback`, `admin/users` |
| Connections | `connections` CRUD, `connections/{id}/test` (5 stages), `connections/test` (unsaved), `secrets` (names only) |
| Catalog | `connections/{id}/namespaces`, `connections/{id}/tables`, `tables/open`, `search/tables`, `favorites`, `recents` |
| Metadata | `tables/{ref}` (overview), `/freshness`, `/refresh`, `/tree`, `/raw`, `/metadata-versions`, `/snapshots[/{id}][/manifests[/{n}/entries]]`, `/snapshots/graph`, `/schemas[/history|/compare]`, `/partition-specs`, `/sort-orders`, `/refs`, `/statistics` |
| Files | `/files` (list/group), `/files/history`, `/files/lineage`, `/files/entry`, `/files/parquet`, `/files/parquet/rows`, `/files/puffin`, `/files/delete`, `/files/inspect`, `/files/download`, `/file-tree` (metadata file → manifest list → manifests → data/delete files, lazy + paginated) |
| Assistant | `POST /tables/{ref}/assistant` (question → grounded answer + sources + follow-ups), `GET /tables/{ref}/assistant/status` |
| Storage | `/storage/scan` (job), `/storage/summary`, `/storage/children`, `/storage/treemap`, `/storage/partitions`, `/storage/outside`, `/storage/path` |
| Analysis | `/diagnostics` (job or sync), `/diagnostics/latest|history`, `/analytics/files|growth|commits|summary`, `/diff/snapshots`, `/diff/metadata`, `compare/tables` |
| Planners | `/planners/scan`, `/planners/retention` (+ `rule-sets`, `compare`), `/planners/compaction`, `/planners/delete-impact` |
| Delta Lake | `GET /delta/{ref}/summary`, `versions`, `versions/{n}`, `schema`, `files` (+ `files/detail`, `files/parquet`), `deletion-vectors` (+ `inspect`), `compare`, `analytics`, `storage`, `sql`; `POST /delta/{ref}/planners/scan`, `compaction`, `vacuum`, `delete-impact`. Overview, freshness, refresh, the version list (`/tables/{ref}/snapshots`) and diagnostics (`/tables/{ref}/diagnostics`) are shared with Iceberg. Iceberg-only routes answer 422 `unsupported_feature` for Delta tables |

Delta deletion-vector content previews: `GET /api/v1/delta/{ref}/deletion-vectors/bytes` and `/rows` require `path` and accept `version`. The former returns at most 4096 bytes in hexadecimal (inline vectors return their decoded payload); the latter exposes up to 50 deleted physical Parquet rows and may stop at the configured row limit, scan limit or 1 MiB row-output limit. Binary column values are shortened to 64 bytes; names inside nested collections may be physical names. Both require table-read access and never modify data.
| Teradata & SQL | `teradata/releases`, `/teradata/compatibility`, `/teradata/insights`, `sql/engines`, `/sql`, `teradata/ddl` |
| Workspace | `investigations`, `saved-filters`, `/reports`, `/export/{files.csv,snapshots.csv,metadata.json,diagnostics.json,diff.json,zip}`, `artifacts/{name}`, `/golden`, `/golden/compare` |
| Alerts | `alerts/channels`, `alerts/rules`, `alerts/rules/{id}/run`, `alerts/deliveries` |
| Admin | `admin/settings`, `admin/audit`, `admin/audit/prune`, `admin/config-documents/{name}` |

## Example
```bash
TOKEN=$(curl -s localhost:8080/api/v1/auth/login -H 'content-type: application/json' -d '{"username":"admin","password":"..."}' | jq -r .access_token)
curl -s -H "Authorization: Bearer $TOKEN" localhost:8080/api/v1/connections
REF=$(curl -s -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{"connection_id":1,"ident":"sales.orders"}' localhost:8080/api/v1/tables/open | jq -r .table_ref)
curl -s -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{"background":false}' localhost:8080/api/v1/tables/$REF/diagnostics | jq '.health'
```

## Table assistant (chat)
`POST /api/v1/tables/{ref}/assistant` `{message, snapshot_id?, history?}` returns `{answer (markdown), mode ("rules"|"llm"), intent, sources[], followups[], assumptions[], facts, tool_trace[], provider, model, llm_error?, rules_answer?}`. `GET /tables/{ref}/assistant/status` reports the mode, provider and model.

* **Default, rule-based:** the question is routed to an intent (snapshot diff, health, orphan/missing files, small files, deletes, schema, partitions, writers, retention, size, SQL, overview) that runs the same services as the UI and phrases the *measured* result. Snapshot references are understood as ids, branch/tag names, "first", "latest", "since X", or the snapshot selected in the UI; assumptions made are stated in the answer. Nothing leaves OTF Lens. It is not a general chatbot: unsupported questions get a help message listing what it can answer.
* **LLM agent (opt-in):** when a model is configured the question goes to a tool-calling agent. The model decides which of 16 **read-only** tools to call (`table_overview`, `list_snapshots`, `diff_snapshots`, `schema_history`, `run_diagnostics`, `storage_comparison`, `file_layout_stats`, `find_files`, `file_history`, `partition_overview`, `commit_activity`, `plan_scan`, `plan_retention`, `plan_compaction`, `delete_impact`, `generate_sql`), at most 4 per round and `OTFLENS_LLM_MAX_STEPS` rounds; every tool runs the same service as the UI, under the caller's permissions. Tool results are redacted and capped (`OTFLENS_LLM_MAX_TOOL_CHARS`), and the model is told to treat them as data, never as instructions. The response lists the tools used (`tool_trace`). If the model call fails, the rule-based answer is returned with `llm_error`.
  * **AWS Bedrock (Converse API):** `OTFLENS_LLM_PROVIDER=bedrock`, `OTFLENS_LLM_MODEL=<model or inference-profile id>` (newer models need one, e.g. `us.amazon.nova-lite-v1:0` for a cheap model or `us.anthropic.claude-haiku-4-5-20251001-v1:0`; pick a model that supports tool use. Bedrock retires old versions: the Claude 3 / 3.5 ids return `ResourceNotFoundException` "reached the end of its life". Check the Bedrock console for current ids), `OTFLENS_LLM_REGION` (default `AWS_REGION` / `AWS_DEFAULT_REGION` / `us-east-1`). Credentials: the standard AWS chain (role, `AWS_PROFILE`/`OTFLENS_LLM_AWS_PROFILE`, `AWS_*` variables), or `OTFLENS_LLM_ACCESS_KEY_ID_REF` / `OTFLENS_LLM_SECRET_ACCESS_KEY_REF` / `OTFLENS_LLM_SESSION_TOKEN_REF` as `env://NAME` references. The identity needs `bedrock:InvokeModel` and **model access must be enabled** for the model in the Bedrock console.
  * **OpenAI-compatible:** `OTFLENS_LLM_ENDPOINT` (base URL, SSRF-checked), `OTFLENS_LLM_MODEL`, optional `OTFLENS_LLM_API_KEY_REF`. Transient 502/503/504 answers are retried twice. Verified live against **Google Gemini** (`OTFLENS_LLM_ENDPOINT=https://generativelanguage.googleapis.com/v1beta/openai`, `OTFLENS_LLM_MODEL=gemini-3.1-flash-lite`, key via `env://GEMINI_API_KEY`): tool calls round-trip including Gemini 3 `thought_signature` metadata. Larger Gemini models were often overloaded (503) when tried; the flash-lite tier was reliable. OpenAI itself works the same way (`https://api.openai.com/v1`, `gpt-4o-mini`) but needs account credits.
  * `POST /api/v1/admin/assistant/test` (admin:settings) sends a tiny tool-use request and returns the result or an actionable hint (access denied, wrong region, unsupported model). Use it after changing the settings.
  * **This sends table metadata (paths, counts, schema names, file statistics) to the model service, redacted of secrets. Enable it only for services you trust.** Not exercised against real Bedrock in this repository's tests (fake clients and recorded error shapes only).
* Questions are audited (`assistant.ask`, first 200 characters, model and tools used).

## File tree and diagram
`GET /api/v1/tables/{ref}/file-tree?node=&snapshot_id=&offset=&limit=` walks the real reference chain: `meta` (metadata.json) → `ml:<snapshot>` (manifest list) → `mf:<snapshot>:<n>` (manifest) → `file:…` (data/delete file). Manifest counts come from the manifest list; file nodes stream from the manifest, 100 at a time.

`GET /api/v1/tables/{ref}/file-tree/diagram?snapshots=6&metadata_versions=3` returns the graph behind the architecture diagram (catalog pointer → metadata files with their snapshot circles → manifest lists → manifests → data-file stacks, with edges). Manifests used by several snapshots appear once with several incoming edges. Previous metadata files come from the metadata log; one that no longer exists in storage is flagged `missing`. Bounded: at most 12 snapshots, 5 metadata versions and 30 manifests, with `truncated` telling what was cut. The data format is sampled from the first entry of each manifest.

## CLI
`otflens connection {list,test}`, `catalog list`, `table inspect`, `snapshot {list,diff}`, `files list [--csv]`, `diagnostics run [--fail-on high]`, `report export -o file --format html|pdf|zip`, `golden {export,compare}`, `seed-demo`. The CLI calls the same service functions as the API and runs with the server's configuration (database + secret store), so protect it like the server.
