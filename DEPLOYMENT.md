# OTF Lens deployment guide

Pick the path that fits; all of them use the same two images (`backend` - also the worker - and `frontend`),
except the single-container host, which uses the all-in-one root [`Dockerfile`](Dockerfile).

| Path | When | Guide |
| --- | --- | --- |
| Google Cloud Run + Neon (one container, auto-deploy from GitHub) | always-on team instance at minimal cost | [docs/DEPLOY_CLOUD_RUN.md](docs/DEPLOY_CLOUD_RUN.md) |
| Local (Compose) | try it, develop | [DOCKER.md](DOCKER.md) |
| Compose "prod" | single host / small team | below + [DOCKER.md](DOCKER.md) |
| Kubernetes manifests | you own kustomize/GitOps | [KUBERNETES.md](KUBERNETES.md) |
| Helm | recommended for Kubernetes | [HELM.md](HELM.md) |
| AWS (ECS Fargate, ECR, IAM, S3) | optional IaC | [TERRAFORM.md](TERRAFORM.md) |
| Monitoring | Prometheus / Grafana / OTel | [docs/MONITORING.md](docs/MONITORING.md) |

> **Validation honesty.** The deployment layer was authored on a machine **without Docker, Helm, kubectl or
> Terraform**. No image has been built or run. Executed locally: `python deploy/validate.py` (YAML parse of all
> compose/k8s/helm-values/workflow/monitoring files, Helm template delimiter balance, Kubernetes hardening and
> reference checks, dashboard JSON + metric names, Terraform/nginx brace balance), `bash -n` on the shell scripts, and
> both smoke-test scripts against a mock HTTP server (success and failure paths). To be verified by CI
> (`ci.yml`) or by you: image builds, Trivy, `docker compose config/up`, `nginx -t`, `helm lint/template`,
> `kubectl kustomize` / dry-run, `terraform validate`, the integration smoke test and the workflows themselves.

## 1. Local

```bash
docker compose up --build
docker compose --profile demo run --rm seed
bash scripts/smoke-test.sh          # PowerShell: .\scripts\smoke-test.ps1
```

## 2. Compose "production"

See [DOCKER.md](DOCKER.md#production-style-run): external PostgreSQL/Redis, `secrets/*.txt`, pinned image tag.
Behind your TLS terminator set `OTFLENS_COOKIE_SECURE=true` (already forced by the prod override) and
`OTFLENS_CORS_ORIGINS`.

## 3. Kubernetes / Helm

Prerequisites: ingress-nginx, cert-manager, metrics-server (HPA), NetworkPolicy-enforcing CNI, managed PostgreSQL 14+
and Redis 6+. Then follow [HELM.md](HELM.md) (or [KUBERNETES.md](KUBERNETES.md)).

## 4. TLS termination and certificates

```mermaid
flowchart LR
  c([Client]) -- HTTPS --> t{{TLS terminator}}
  t -- HTTP, X-Forwarded-Proto --> o[otflens nginx / ingress] --> app[backend + frontend]
```

**Kubernetes with cert-manager** (the Ingress and Helm chart already carry the annotation/`tls` block):

```yaml
apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata:
  name: letsencrypt-prod
spec:
  acme:
    server: https://acme-v02.api.letsencrypt.org/directory
    email: platform@example.com
    privateKeySecretRef:
      name: letsencrypt-prod-account-key
    solvers:
      - http01:
          ingress:
            ingressClassName: nginx
```

The annotation `cert-manager.io/cluster-issuer: letsencrypt-prod` makes cert-manager create the `otflens-tls`
Secret referenced by `spec.tls[].secretName`. Use a `letsencrypt-staging` issuer first to avoid rate limits; for
internal CAs use a `ClusterIssuer` of type `ca`/`vault`. Check: `kubectl -n otflens get certificate,certificaterequest`.

**Compose / VM:** use `deploy/nginx/tls.conf.example` (copy to `conf.d/tls.conf`, mount `fullchain.pem`/`privkey.pem`
read-only, publish `443:8443`) and obtain certificates with certbot or your CA; reload with
`docker compose exec nginx nginx -s reload`. HSTS is sent only from the TLS server block - enable it only after you
are sure HTTPS works everywhere.

**AWS:** terminate on the ALB with an ACM certificate (`certificate_arn` in Terraform).

Whatever terminates TLS must pass `X-Forwarded-Proto: https`, not buffer `/api/v1/jobs/*/events` (SSE), and allow
long-lived connections (ALB idle timeout is set to 3600 s in the Terraform module).

## 5. Upgrade and rollback

Order of operations for every release (schema first, then code):

1. Back up PostgreSQL (section 6).
2. Run migrations: Helm does it in a pre-upgrade hook Job; with plain manifests run `migration-job.yaml`; with Compose the
   backend container runs `alembic upgrade head` when `OTFLENS_RUN_MIGRATIONS=true`.
3. Roll out backend/worker/frontend (`helm upgrade --atomic` rolls back automatically if pods never become ready).
4. Verify: `/readyz`, `scripts/smoke-test.sh`, dashboards.

Rollback:

| Layer | Command |
| --- | --- |
| Helm | `helm rollback otflens <rev> -n otflens --wait` |
| kubectl | `kubectl -n otflens rollout undo deploy/otflens-backend` (+ worker, frontend) |
| Compose | set `OTFLENS_VERSION` to the previous tag and `docker compose -f ... up -d --no-build` |

**Schema:** migrations are forward-only. Write them backward compatible (expand/contract) so the previous version
still runs against the new schema; if a migration must be reverted, restore the backup taken in step 1
(or `alembic downgrade <rev>` only if that migration ships a tested downgrade).

## 6. PostgreSQL backup and restore

Managed services: enable automated backups + point-in-time recovery (RDS/Cloud SQL/Azure) and test restores.

Logical backups (any PostgreSQL, run from a host that can reach the DB; credentials via `PGPASSWORD` or `~/.pgpass`):

```bash
# backup (custom format, compressed, consistent snapshot)
pg_dump --format=custom --no-owner --dbname "postgresql://USER@HOST:5432/otflens" \
  --file "otflens-$(date +%F-%H%M).dump"

# restore into an empty database
createdb -h HOST -U USER otflens_restored
pg_restore --no-owner --clean --if-exists --dbname "postgresql://USER@HOST:5432/otflens_restored" otflens-YYYY-MM-DD-HHMM.dump
```

Compose (local stack): `docker compose exec -T postgres pg_dump -U otflens -Fc otflens > otflens.dump` and
`docker compose exec -T postgres pg_restore -U otflens -d otflens --clean --if-exists < otflens.dump`.

Kubernetes: a nightly `CronJob` running `pg_dump` into object storage works well (use the `postgres:16` image,
the same Secret for the URL, and a role that can write to a dedicated, encrypted, versioned bucket - the S3 Terraform
module provides one). Redis holds only cache/broker data and does not need backup; the demo MinIO volume is
disposable. Store dumps encrypted, keep several generations, and rehearse a restore at least quarterly.

## 7. Configuration reference

All settings are `OTFLENS_*` environment variables (see `.env.example`, `deploy/k8s/configmap.yaml`,
Helm `config.*`). Required in production: `OTFLENS_SECRET_KEY`, `OTFLENS_DATABASE_URL`, `OTFLENS_REDIS_URL`
(and `OTFLENS_CELERY_BROKER_URL` with `JOBS_MODE=celery`), `OTFLENS_COOKIE_SECURE=true`, explicit
`OTFLENS_CORS_ORIGINS`. Keep `OTFLENS_ALLOW_PRIVATE_ENDPOINTS=false` outside the local demo. On a shared or public
instance set `OTFLENS_ALLOW_SERVER_SECRET_REFS=false` so only administrators can use `env://` / `local://` references
(the all-in-one image does). `OTFLENS_FRONTEND_DIST` makes the API serve a built web UI from that directory.

## 8. CI/CD

| Workflow | Trigger | Does |
| --- | --- | --- |
| `ci.yml` | PR / push | backend ruff+mypy+pytest (Postgres/Redis services), frontend eslint+tsc+vitest+build, pip-audit, npm audit, bandit, gitleaks, deploy-config validation (helm/kustomize/terraform/compose), image builds + Trivy, compose integration + seed + smoke test |
| `release.yml` | tag `v*.*.*` | multi-arch images to GHCR with provenance + SBOM, cosign keyless signing, Helm chart to OCI, GitHub release |
| `deploy.yml` | after CI on `main` / manual | push `sha-<commit>` images, Helm deploy to **staging**, then **production** behind the `production` environment's required reviewers |

Required repository configuration: secret `KUBE_CONFIG` (base64 kubeconfig; ideally per environment), variables
`STAGING_HOST`, `PRODUCTION_HOST`, optional `CLUSTER_ISSUER`; environments `staging` and `production` (add required
reviewers to `production`); `GITLEAKS_LICENSE` only for organisation repos. `ci.yml` assumes
`backend/pyproject.toml` has a `dev` extra (ruff, mypy, pytest) and the frontend defines `eslint`, `tsc`, `vitest`
and a `build` script. The Trivy action is pinned to a patch tag (it publishes no major tags); other actions are pinned by major.
Replace `your-org/otf-lens` image references and the `OWNER` label in `backend/Dockerfile` with your values.
