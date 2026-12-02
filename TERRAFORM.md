# OTF Lens on AWS with Terraform (optional)

Terraform code in `deploy/terraform/`. **Nothing is applied automatically**; every component is behind an
`enable_*` toggle (all default `false` in `variables.tf`).

> **Validation status.** `terraform` was **not installed** when this was written: the code has **not** been
> `fmt`-ed, `init`-ed, `validate`-d or planned. Locally, only a bracket/brace balance check ran
> (`deploy/validate.py`). CI runs `terraform init -backend=false && terraform validate` (and an advisory
> `terraform fmt -check`) in job `deploy-config`. Expect to run `terraform fmt -recursive` and fix minor
> issues on first use. Cost figures below are rough orders of magnitude, not quotes.

## Layout

```
deploy/terraform/
  versions.tf  variables.tf  main.tf  outputs.tf  terraform.tfvars.example
  modules/
    s3/       encrypted (SSE-S3 or KMS), versioned bucket, public-access block, TLS-only policy, lifecycle
    iam/      read-only role: s3:GetObject/ListBucket on named buckets, glue:Get*, optional kms:Decrypt;
              trust for ECS tasks and/or EKS IRSA
    ecr/      repositories with scan-on-push, immutable tags, lifecycle policy
    network/  VPC, public/private subnets, optional NAT, free S3 gateway endpoint
    ecs/      Fargate: ALB (HTTPS if certificate), backend + worker + frontend services, logs, execution role
```

```mermaid
flowchart LR
  internet([Internet]) --> alb[ALB<br/>idle timeout 1h for SSE]
  alb -->|/| fe[ECS frontend]
  alb -->|/api/* /readyz| be[ECS backend]
  wk[ECS worker]
  be & wk --> sm[(Secrets Manager)]
  be & wk -->|task role: read-only| s3[(S3 buckets)]
  be & wk --> glue[(Glue catalog)]
  be & wk --> rds[(RDS PostgreSQL - you provide)]
  be & wk --> ec[(ElastiCache Redis - you provide)]
```

PostgreSQL and Redis are **not** created here (bring RDS/ElastiCache; allow the output
`service_security_group_id` in their security groups). Secrets are created by you in Secrets Manager and passed as
ARNs, so Terraform state never contains their values.

## Usage

```bash
cd deploy/terraform
cp terraform.tfvars.example terraform.tfvars   # git-ignored; edit
terraform init
terraform plan -out plan.tfplan
terraform apply plan.tfplan
```

Typical progressions:

1. **Read-only access only** (cheap): `enable_iam = true`, `data_bucket_arns = [...]` -> use `iam_role_arn` for IRSA
   (`eks.amazonaws.com/role-arn` on the ServiceAccount) with the Helm chart.
2. **+ registry:** `enable_ecr = true`, push images from `release.yml` (or your CI) to the ECR URLs.
3. **Full ECS stack:** `enable_network`, `enable_iam`, `enable_ecs` plus `backend_image`, `frontend_image`,
   `app_secret_arns`, `certificate_arn`. Without `enable_nat_gateway`, tasks run in public subnets with public IPs
   (security groups still only admit the ALB); with it they run privately (NAT costs roughly USD 30+/month plus data).

Guards in `main.tf` fail the plan early when toggles are inconsistent (e.g. `enable_ecs` without network/IAM).

## Security notes

- Role policy lists explicit bucket ARNs - no `s3:*`, no wildcards on buckets; `glue:Get*` scoped through
  `glue_resource_arns` (defaults to `*`: narrow it).
- ECS tasks: read-only root filesystem, non-root user, all capabilities dropped, secrets injected from Secrets Manager.
- ECR tags are immutable; deploy by version tag/digest.
- With no `certificate_arn` the ALB serves plain HTTP - acceptable for a throw-away test only.
- Use a remote backend with locking (see `versions.tf`) for anything shared.
- Migrations: `run_migrations_on_start` defaults to true; with more than one backend task prefer
  `aws ecs run-task` with command `alembic upgrade head` and set it to false.
