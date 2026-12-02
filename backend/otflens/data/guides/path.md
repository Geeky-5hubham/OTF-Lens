# Path-only and filesystem warehouses

## Path-only connections (`catalog_type` = `path`)
No catalog is needed: open a table by storage location (a table directory or a `*.metadata.json` file). The format is detected automatically. The connection must list at least one **allowed prefix** that contains the table; locations outside are refused.

## Filesystem catalog (`catalog_type` = `filesystem`)
Treats a warehouse prefix laid out as `<warehouse>/<namespace>/<table>/metadata/*.metadata.json` (Hadoop-style) as a catalog. The latest metadata file is chosen from `version-hint.text` or the highest version number. Useful for MinIO/S3 warehouses written by Spark's Hadoop catalog and for the demo data.

## Local filesystem storage (`storage_type` = `local`)
Disabled unless the server operator whitelists directories with `OTFLENS_LOCAL_STORAGE_ROOTS` (JSON list). Demo Mode adds the demo warehouse automatically.

## Other catalogs on the roadmap
Unity Catalog, Polaris, Hive Metastore, Nessie and JDBC are extension points of the catalog plugin interface (`CatalogPlugin`). Polaris, Nessie and Unity expose REST endpoints that already work with the *Iceberg REST Catalog* connection type.
