# Iceberg REST Catalog

Works with any server implementing the Iceberg REST catalog specification (Apache Polaris, Nessie's REST endpoint, Unity Catalog's Iceberg REST endpoint, Gravitino, ...). Only the REST protocol is used.

## Connection settings
| Field | Value |
|-------|-------|
| Catalog type | `rest` |
| `uri` | catalog base URL, e.g. `https://catalog.example.com/api/catalog` (SSRF rules apply, see below) |
| `warehouse` | warehouse identifier required by some servers |
| `prefix` | optional URL prefix for multi-warehouse servers |
| `token` | bearer token (stored encrypted; shown only as `secret://` reference) |
| `credential` | OAuth2 client credentials as `client_id:client_secret` |
| `oauth2_server_uri`, `scope` | token endpoint and scope when using `credential` |
| `verify_ssl` | keep `true` in production |

## Storage
The REST catalog returns metadata locations; OTF Lens reads files with the **storage** credentials of the connection (separate from the catalog credential). Credential vending by the catalog is not used.

## Network rules
OTF Lens refuses catalog URLs that resolve to cloud metadata addresses (169.254.0.0/16) and, unless `OTFLENS_ALLOW_PRIVATE_ENDPOINTS=true` or the host is listed in `OTFLENS_ENDPOINT_ALLOWLIST`, to private/loopback ranges.

## Troubleshooting
* *Catalog authentication failed* - the token/credential was rejected or expired.
* *Catalog endpoint returned 404* - the URI probably is not the REST root (check `/v1`, `prefix`, `warehouse`).
* *Cannot reach the catalog endpoint* - check DNS, proxy and TLS.
