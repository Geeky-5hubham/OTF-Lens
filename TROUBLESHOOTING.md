# Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `401 authentication_failed` after some time | session expired or revoked | sign in again (TTL `OTFLENS_SESSION_TTL_MINUTES`) |
| `403 Missing CSRF header` | cookie-authenticated mutation without header | send `X-Requested-With: otflens` (the SPA does) or use a Bearer token |
| `path_not_authorized` | path outside the table's location / traversal | only files under the selected table (and configured extra prefixes) are readable |
| `endpoint_blocked` | catalog/storage URL points to a private or metadata address | add the host to `OTFLENS_ENDPOINT_ALLOWLIST` or set `OTFLENS_ALLOW_PRIVATE_ENDPOINTS=true` on trusted networks |
| *This location is not covered by the connection's allowed storage prefixes* | opening by path without a matching allowed prefix | add `s3://bucket/prefix/` to the connection |
| Catalog stage fails with "Catalog authentication failed" | wrong/expired token or credential | update the secret; for OAuth check `oauth2_server_uri` and `scope` |
| Storage stage "Access denied" | identity lacks `s3:GetObject`/`s3:ListBucket` | grant read on the table prefix; without list rights storage comparison is skipped |
| "Storage credentials have expired" | temporary credentials | refresh/assume the role again |
| Storage views say `ready: false` | storage comparison not built yet | run *Scan storage* (job) or use *metadata-only* mode |
| Orphan list is empty although files are stray | files newer than the grace period | lower `orphan_grace_hours` in Administration > thresholds |
| Diagnostics `SKIPPED` | listing/permissions unavailable | see the finding text; skipped checks never reduce the score |
| `unsupported_feature`: format version / Puffin footer compressed | feature outside this build | see the error hint; V1-V3 supported, Puffin footers must be uncompressed |
| Hudi table "contract-only" | plugin is an extension contract | see `docs/PLUGINS.md` |
| Delta table fails with "reader feature(s) not supported" / "v2 checkpoints" | the table uses a protocol feature that needs data outside the filesystem log | not supported; the message names the feature |
| Delta table shows "Partial history" | older commits were cleaned up; the table was rebuilt from the latest checkpoint | normal after log cleanup; earlier versions cannot be inspected |
| Delta table missing from the Glue catalog tree | Glue table lacks `table_type=DELTA` or `spark.sql.sources.provider=delta` | register it with those parameters, or open it by storage path |
| Everything slow on first open | the manifest index is being built | it is built once per metadata file (progress shown); subsequent views are instant |
| New snapshots not visible | cached handle | use the *refresh* banner/`POST /refresh` |
| Windows: `file:///C:/...` tables fail in PyIceberg | PyIceberg local FS limitation | OTF Lens itself reads them; use plain `C:/...` paths only when handing them to PyIceberg |
| `/readyz` 503 | database or Redis unreachable | check `OTFLENS_DATABASE_URL` / `OTFLENS_REDIS_URL` |
| Reports/PDF fail | reportlab missing | reinstall dependencies (`pip install -e backend`) |

Quote the `correlation_id` from any error (also the `X-Request-ID` header) when asking for help - it ties the response to the JSON log lines.

## "Account temporarily locked" / sign-in keeps failing
* After OTFLENS_LOGIN_LOCK_AFTER failed sign-ins (default 5) an account is locked for OTFLENS_LOGIN_LOCK_MINUTES (default 15); the message shows the minutes left. Wrong password is the usual cause: the shared copy's admin password is random (see `.share\credentials.txt`), not the dev-copy password.
* Unlock on the server: `otflens user unlock <name>` (shared copy: `.\scripts\share-lan.ps1 -Unlock admin`). New password: `otflens user reset-password <name>` (`-ResetPassword admin`).
* Behind a reverse proxy every sign-in looked like it came from the proxy's address, so all devices shared one rate limit and the audit log showed 127.0.0.1. Run uvicorn with `--proxy-headers --forwarded-allow-ips <proxy ip>` and make the proxy send `X-Forwarded-For` (the shared-copy script does; the compose stack sets `FORWARDED_ALLOW_IPS` for nginx, untested without Docker).
