# OTF Lens Helm chart

Chart: `deploy/helm/otflens` (details and value table in its [README](deploy/helm/otflens/README.md)).

> **Validation status.** `helm` was **not installed** when the chart was written, so it has **not** been
> rendered or linted locally. Verified locally: `Chart.yaml`/`values*.yaml` parse, every `.Values.*` path used in
> templates exists in `values.yaml`, and `{{ }}`/`if`/`range`/`with`/`define` vs `end` are balanced in every template
> (`deploy/validate.py`). CI runs `helm lint` + `helm template` for the prod and dev profiles
> (job `deploy-config`). Run `helm lint` and `helm template` yourself before the first install.

## Install

```bash
# one-time: the Secret (keys: secret-key, bootstrap-admin-password, database-url, redis-url, celery-broker-url)
kubectl create namespace otflens
kubectl -n otflens create secret generic otflens-secrets ...   # see deploy/helm/otflens/README.md

helm upgrade --install otflens deploy/helm/otflens -n otflens \
  -f deploy/helm/otflens/values-prod.yaml \
  --set ingress.host=otflens.example.com \
  --set backend.image.tag=1.2.3 --set frontend.image.tag=1.2.3 \
  --atomic --timeout 10m
```

From the OCI registry published by `release.yml`:

```bash
helm upgrade --install otflens oci://ghcr.io/<owner>/charts/otflens --version 1.2.3 -n otflens -f my-values.yaml
```

## How it fits together

```mermaid
sequenceDiagram
  participant H as helm upgrade
  participant J as pre-upgrade Job (alembic)
  participant K as Kubernetes
  H->>J: run migration hook (needs existing Secret)
  J-->>H: complete
  H->>K: apply ConfigMap, Deployments, Services, Ingress, HPA, PDB, NetworkPolicies
  K-->>H: rollout ready (--atomic rolls back on failure)
```

## Profiles

| File | Use |
| --- | --- |
| `values.yaml` | Safe defaults: 2 backend replicas + HPA, worker + HPA, 2 frontend, TLS ingress, NetworkPolicies on, external DB/Redis. |
| `values-dev.yaml` | Single replicas, no HPA/PDB/NetworkPolicy, no TLS, chart-rendered **dev-only** Secret (`secret.create=true`). |
| `values-prod.yaml` | `existingSecret: otflens-secrets`, 3+ backend replicas, cert-manager issuer, NetworkPolicies. |

## Secrets and external services

- **Preferred:** `existingSecret` (create via External Secrets / Sealed Secrets / SOPS / `kubectl create secret`).
- DB and Redis URLs can come from separate Secrets: `externalDatabase.existingSecret[Key]`, `externalRedis.existingSecret[Key|brokerSecretKey]`.
- `secret.create=true` renders a Secret from values - credentials then live in the Helm release object. Dev/test only;
  it also disables the migration hook (the backend entrypoint migrates instead).

## Rollback

```bash
helm history otflens -n otflens
helm rollback otflens <REVISION> -n otflens --wait
```

Rolling back does **not** revert database migrations; see `DEPLOYMENT.md` (upgrade/rollback, backups).
