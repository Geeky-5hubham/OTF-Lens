# Extending OTF Lens (plugins)

All contracts live in `backend/otflens/plugins/base.py`; built-ins are registered in `plugins/bootstrap.py`.

## Add a table format
1. Implement `FormatPlugin` (`detect`, `load_table`, `status`) and a `TableHandle` (`table`, `capabilities`, `list_versions`, `schema_history`, `list_files`, `logical_tree`, `classify_path`, `raw_metadata`) that maps into the domain model - see `formats/delta.py` and `formats/hudi.py` for compact examples and `tests/test_catalogs_extensions.py` for fixtures.
2. Declare what the UI may show in `TableCapabilities.supports` - the frontend only renders sections that are listed.
3. Register it in `bootstrap.py`. Keep `status = "contract-only"` until exploration endpoints (index, trees, diagnostics) work; `open_handle` refuses non-`supported` formats with a clear error.
4. Add diagnostics whose `applicable_formats` include the new format.

`formats/delta.py` is the reference for a format that has its own services (`services/delta*.py`), routes (`api/routes/delta.py`) and UI
(`features/delta/`) because its metadata is a transaction log rather than snapshots and manifests. Iceberg-only routes call
`table_service.require_iceberg`, so other formats get a clear 422 instead of a crash. Delta reads the JSON log (from version 0, or
from the latest complete classic single-file or multipart checkpoint when older commits are gone or the history is very long),
validates the protocol, and reads deletion vectors (file `u`/`p` and inline `i`, with checksum, size and cardinality checks).
Not supported, and rejected with a named reason: v2 checkpoints, catalog-managed tables and unknown reader features.
Glue resolves tables marked as Delta by `table_type` or `spark.sql.sources.provider`; the Glue listing includes them with a format hint.

## Add a catalog
Subclass `CatalogPlugin` (`list_namespaces`, `list_tables`, `resolve_table`, `test`) in `catalogs/`, map vendor errors to `CatalogAuthError`/`CatalogError`/`NotFound` with a `hint`, validate every URL with `validate_outbound_url`, resolve credentials only via the injected `resolve()` callback, register with `reg.register_catalog("type", Cls)`, add the type to `connections.CATALOG_TYPES`, write a guide in `data/guides/`, and test with HTTP mocking (see the REST/Glue tests).

## Add a storage backend
Subclass `StorageBackend` (`list`, `list_dirs`, `stat`, `read_range`, `open`, `check_access`). Never use it directly - services receive an `AuthorizedStorage`. Map provider errors to `StorageAuthError`, `StoragePermissionError`, `ObjectMissing`. Wire it in `services/connections.build_storage_backend` and add the type to `STORAGE_TYPES`.

## Add a file reader
Subclass `FileReaderPlugin` (`extensions`, `inspect`). Readers must be bounded: size-check footers, stream rows, reject malformed input with `MalformedFile`, unsupported encodings with `UnsupportedFeature`. Register with `reg.register_reader`.

## Add a diagnostic
Subclass `_Diag` in `services/diagnostics.py` (or any `DiagnosticPlugin`): set `id`, `title`, `category`, `default_severity`, `applicable_formats`, `required_capabilities`, `health_dimension` (`metadata|layout|delete|statistics`) and `needs_storage`. `run(ctx)` returns findings with evidence, measured values, why/impact/recommendation. Return `PASS` when healthy, `na()` when the feature does not apply, `skip()` when the check cannot run - those never lower the score. Add it to `ALL_DIAGNOSTICS` and write a test with a generated fixture that triggers it.

## Add compatibility / SQL / DDL knowledge
Edit the YAML documents in `backend/otflens/data/` (or upload overrides under *Administration*). Do not encode vendor claims in Python.
