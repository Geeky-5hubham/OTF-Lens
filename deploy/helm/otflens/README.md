# OTF Lens Helm chart

Deploys the OTF Lens API (`backend`), Celery `worker` and static web UI (`frontend`) with
HPA, PDB, NetworkPolicies, an Ingress (+ a dedicated unbuffered SSE ingress) and a
pre-install/pre-upgrade migration Job. PostgreSQL, Redis and object storage are **external**
(managed services); the chart ships no databases and no default credentials.

> Authoring note: this chart was written without `helm` available on the authoring machine, so
> it has **not been rendered or linted locally**. CI should run `helm lint` and `helm template`
> (see `.github/workflows/ci.yml`). Run them yourself before the first install.

## Prerequisites

- Kubernetes >= 1.25, ingress-nginx, (optional) cert-manager, a NetworkPolicy-enforcing CNI
- A PostgreSQL 14+ database and a Redis 6+ instance reachable from the cluster
- Container images pushed to a registry (see `release.yml`, GHCR by default)

## Create the Secret (once)

```bash
kubectl create namespace otflens
kubectl -n otflens create secret generic otflens-secrets \
  --from-literal=secret-key="$(openssl rand -hex 32)" \
  --from-literal=bootstrap-admin-password="$(openssl rand -base64 24)" \
  --from-literal=database-url='postgresql+psycopg://USER:PASSWORD@HOST:5432/otflens' \
  --from-literal=redis-url='rediss://:PASSWORD@HOST:6379/0' \
  --from-literal=celery-broker-url='rediss://:PASSWORD@HOST:6379/1'
```

Key names can be remapped with `secretKeys.*`; the database and Redis URLs can live in a different
Secret via `externalDatabase.existingSecret` / `externalRedis.existingSecret`.

## Install / upgrade

```bash
helm lint deploy/helm/otflens -f deploy/helm/otflens/values-prod.yaml

helm upgrade --install otflens deploy/helm/otflens \
  --namespace otflens --create-namespace \
  -f deploy/helm/otflens/values-prod.yaml \
  --set ingress.host=otflens.example.com \
  --set backend.image.repository=ghcr.io/your-org/otf-lens/backend \
  --set frontend.image.repository=ghcr.io/your-org/otf-lens/frontend \
  --set backend.image.tag=1.2.3 --set frontend.image.tag=1.2.3 \
  --atomic --timeout 10m
```

Dev / kind cluster (credentials rendered from values - dev only):

```bash
helm upgrade --install otflens deploy/helm/otflens -n otflens --create-namespace \
  -f deploy/helm/otflens/values-dev.yaml
```

## Rollback / uninstall

```bash
helm history otflens -n otflens
helm rollback otflens <REVISION> -n otflens --wait
helm uninstall otflens -n otflens
```

Database migrations are forward-only: rolling back the chart does **not** downgrade the schema.
Keep migrations backward compatible for one release, or restore from a backup (see DEPLOYMENT.md).

## Key values

| Value | Purpose |
| --- | --- |
| `existingSecret` | Secret with app secrets (recommended). |
| `externalDatabase.*`, `externalRedis.*` | Where the DB / Redis URLs come from. |
| `config.*` | Non-secret `OTFLENS_*` settings (CORS, OIDC, LDAP, allow-list, ...). |
| `config.extra` | Any additional `OTFLENS_*` variable. |
| `backend.* / worker.* / frontend.*` | Image, replicas, resources, autoscaling, PDB, scheduling. |
| `ingress.*` | Host, class, TLS, cert-manager issuer, extra annotations. |
| `networkPolicy.*` | Namespaces of ingress controller / Prometheus, CIDRs of the managed DB/Redis. |
| `backend.migrations.enabled` | Run `alembic upgrade head` as a pre-install/pre-upgrade hook Job. |

## Notes

- With `secret.create=true` (dev only) the migration hook is skipped (the hook would run before the
  chart's Secret exists) and the backend entrypoint migrates on start instead; keep `replicaCount: 1`.
- The index cache is an `emptyDir` with `sizeLimit` (derived data, per pod, multi-replica safe).
- The SSE route `/api/v1/jobs` has its own Ingress object with `proxy-buffering: "off"` and 1h timeouts.
