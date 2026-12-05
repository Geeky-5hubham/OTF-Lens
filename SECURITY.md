# Security

## Threat model (summary)
OTF Lens holds credentials for catalogs and object stores and lets users point the server at storage paths and URLs. Main risks: credential disclosure, SSRF through user-supplied endpoints, path traversal / cross-table reads, privilege escalation between roles, and exfiltration through exports/logs.

## Controls (all covered by automated tests)
| Risk | Control | Where |
|------|---------|-------|
| Secrets at rest | Raw credentials are converted to `secret://` references and stored Fernet-encrypted (`OTFLENS_SECRET_KEY`); connection rows keep references only | `services/connections.py`, `secure.py` |
| Secret leakage | `redact()` applied to API responses, audit details, exports, logs (`JsonFormatter`), alert payloads, error messages; secret *values* never returned | `secure.py` |
| Secret references | `env://`, `secret://`, `local://` (confined to `OTFLENS_SECRET_FILES_DIR`, `..` rejected). Non-admins may only reference `secret://` values they own, list only their own secret names, and cannot overwrite others'; `OTFLENS_ALLOW_SERVER_SECRET_REFS=false` restricts `env://`/`local://` in connections to administrators | `secure.py`, `services/connections.py` |
| SSRF | catalog/storage/webhook/OIDC URLs resolved and checked: cloud metadata ranges always blocked; private/loopback blocked unless allow-listed (`OTFLENS_ENDPOINT_ALLOWLIST`, `OTFLENS_ALLOW_PRIVATE_ENDPOINTS`); only http(s); redirects not followed for webhooks/OIDC | `secure.validate_outbound_url` |
| Path traversal / arbitrary read | one choke point: URI normalisation, `..` (also percent/double-encoded), control chars, backslashes rejected; prefix match on segment boundary; handles are scoped to the *table* location; local storage only under `OTFLENS_LOCAL_STORAGE_ROOTS` with realpath checks | `storage/paths.py`, `storage/base.py`, `services/table_service.py` |
| Bulk download / DoS | download size limit, bounded Parquet footer, row-preview cap, bounded manifest concurrency, request rate limit | settings |
| AuthN | bcrypt (cost 12), password policy, lockout after 5 failures (15 min), revocable server-side sessions (JWT id), HttpOnly+SameSite cookie, optional `Secure`, LDAP (bind as user, empty password rejected), OIDC code flow (issuer/audience/nonce/state, JWKS verification) | `auth/` |
| AuthZ | roles viewer < analyst < connection_manager < admin; permission strings per endpoint; private connections invisible (404) to others; sharing requires `connections:share` | `auth/security.py`, `api/deps.py` |
| CSRF | cookie-authenticated mutations require `X-Requested-With: otflens`; Bearer requests are exempt | `api/deps.py` |
| Audit | login/failed login, connection create/update/delete/test, table open/refresh, downloads, report/export, investigation sharing, admin changes; secrets never logged | `audit_logs` |
| LLM assistant | optional (`OTFLENS_LLM_*`, AWS Bedrock or OpenAI-compatible); a read-only tool-calling agent, tool output redacted/capped and treated as data not instructions, no write or shell tools, bounded steps; endpoint SSRF-checked; but **table metadata is sent to the model service** - off by default | `services/assistant_agent.py`, `services/llm.py` |
| Spreadsheet injection | CSV exports prefix cells starting with `= + - @` | `services/exports.py` |
| DDL injection | generated DDL escapes identifiers/strings, never resolves secrets, never executes | `services/sqlgen.py` |
| Read-only guarantee | no code path writes to table storage; planners are simulations | by construction + tests |
| Containers / K8s | non-root, read-only rootfs, dropped capabilities, seccomp, network policies (see deploy docs) | `deploy/` |

## Hardening checklist for production
1. Set `OTFLENS_ENV=production`, a random `OTFLENS_SECRET_KEY` (>= 32 bytes) and `OTFLENS_BOOTSTRAP_ADMIN_PASSWORD`; rotate the secret key by re-entering stored secrets (ciphertexts become unreadable on change).
2. Terminate TLS in front (nginx/ingress) and set `OTFLENS_COOKIE_SECURE=true`.
3. Use IAM roles / IRSA instead of static keys; give the storage identity read-only access to the specific prefixes.
4. Keep `OTFLENS_ALLOW_PRIVATE_ENDPOINTS=false`; allow-list only the internal hosts you need. On multi-user/public instances also set `OTFLENS_ALLOW_SERVER_SECRET_REFS=false`.
5. Prefer SSO (OIDC) and disable local sign-in (`OTFLENS_ALLOW_LOCAL_AUTH=false`) once configured.
6. Restrict who gets `connection_manager`/`admin`. Review the audit log.
7. Run behind the provided NetworkPolicies; egress only to catalogs/storage/IdP.

## Known limitations
* A REST/Glue catalog is *trusted* to return metadata locations; those locations (not siblings) become readable by that connection's storage credentials.
* In-process rate limiting is per replica.
* Logs from third-party libraries are redacted by pattern only (known token shapes).
* Secret-key rotation is manual.

Report vulnerabilities privately to the maintainers; do not open public issues.
