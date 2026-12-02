# Teradata compatibility and DDL generation

OTF Lens does **not** ship verified statements about which Iceberg features a Teradata release supports.

* The compatibility matrix is configuration (`teradata_compat` document). Every Teradata release starts with status `unknown` and `requires_confirmation: true`.
* An administrator records `supported` / `partial` / `unsupported` together with a `source` (official documentation) or `confirmed_by` in *Administration > Config documents*. Claims without a source are rejected.
* The `illustrative-demo` release exists only so Demo Mode can show every status; it is not a Teradata release.

## DDL generator
Generates `CREATE AUTHORIZATION` and `CREATE DATALAKE` previews from a saved connection. Templates are configuration (`ddl_templates` document), are marked **unverified**, and identifiers/strings are escaped. Credentials are never resolved into the output - placeholders such as `<SET_SECRET_ACCESS_KEY>` mark where you enter them. OTF Lens never executes the statements.

## SQL generator
Spark and Trino templates reference their official documentation. Teradata read templates are unverified and time-travel / branch / tag / metadata queries are intentionally unavailable until a verified template is configured (`sql_profiles` document).
