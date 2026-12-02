# AWS Glue Data Catalog

OTF Lens reads Iceberg tables registered in the AWS Glue Data Catalog through PyIceberg's `GlueCatalog`.

## Connection settings
| Field | Value |
|-------|-------|
| Catalog type | `glue` |
| `region` | e.g. `eu-west-1` (required unless provided by the environment) |
| `catalog_id` | AWS account id of the catalog (optional; defaults to the caller's account) |
| `profile` | optional named AWS profile on the OTF Lens server |
| `access_key_id` / `secret_access_key` / `session_token` | optional static credentials. Stored encrypted; the API only returns `secret://` references |

If no keys are given the standard AWS credential chain is used (environment, shared config, container/instance role, IRSA).

## Storage
Glue only stores the pointer to the table metadata. Add an **S3 storage** section (see *Amazon S3*) with credentials that can read the table's bucket. Catalog and storage credentials are separate on purpose: the catalog identity often differs from the data-lake reader.

## Minimum IAM permissions
Catalog identity: `glue:GetDatabases`, `glue:GetDatabase`, `glue:GetTables`, `glue:GetTable`.
Storage identity: `s3:GetObject`, `s3:ListBucket` (and `s3:GetBucketLocation`) on the table prefixes. OTF Lens never writes.

## Troubleshooting
* *No AWS credentials available* - set keys, a profile, or run the server with an IAM role.
* *AWS credentials have expired* - refresh the temporary credentials / session token.
* *Glue denied access* - grant the Glue permissions above (check Lake Formation grants as well).
