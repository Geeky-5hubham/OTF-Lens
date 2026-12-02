# OTF Lens on Kubernetes (plain manifests + Kustomize)

> **Validation status.** `kubectl`, `kustomize` and `helm` were **not available** where this was authored.
> Locally verified: every manifest parses as YAML and passes structural checks in `deploy/validate.py`
> (kind/name present, hardening fields, kustomization resources exist, no real Secret committed).
> **Not verified:** schema validation, `kubectl kustomize`, server-side dry-run, actual rollout.
> CI runs `kubectl kustomize deploy/k8s` (job `deploy-config`); run
> `kubectl apply -k deploy/k8s --dry-run=server` against your cluster before the first rollout.

Manifests live in `deploy/k8s/`. For templated installs prefer the Helm chart (`HELM.md`).

## What is deployed

```mermaid
flowchart TB
  user([Users]) --> ing[Ingress nginx<br/>TLS via cert-manager]
  ing -->|/| fe[Service frontend :8080]
  ing -->|/api| be[Service backend :8000]
  ing -->|/api/v1/jobs - SSE, unbuffered| be
  fe --> fepods[Deployment frontend x2]
  be --> bepods[Deployment backend HPA 2-10]
  wk[Deployment worker HPA 1-10]
  bepods & wk --> pg[(External PostgreSQL)]
  bepods & wk --> rd[(External Redis)]
  bepods & wk -->|443| s3[(S3 / Glue / OIDC)]
  job[Job migrate<br/>alembic upgrade head] --> pg
```

| File | Content |
| --- | --- |
| `namespace.yaml` | Namespace `otflens`, Pod Security **restricted** (enforce/audit/warn). |
| `serviceaccount.yaml` | SA without API token (annotate for IRSA / Workload Identity). |
| `configmap.yaml` | Non-secret `OTFLENS_*` config. Edit CORS origins to your host. |
| `secret.example.yaml` | **Placeholders only**, deliberately *not* in the kustomization. |
| `deployment-*.yaml`, `services.yaml` | backend / worker / frontend, ClusterIP services. |
| `ingress.yaml` | `ingressClassName: nginx`, TLS, plus a second Ingress `otflens-sse` for `/api/v1/jobs` (buffering off, 1h timeouts). |
| `hpa.yaml`, `pdb.yaml` | autoscaling/v2 (CPU/memory) and PodDisruptionBudgets. |
| `networkpolicy.yaml` | default-deny + DNS, ingress-controller -> frontend/backend, Prometheus -> backend, backend/worker -> DB/Redis CIDR + HTTPS egress. |
| `migration-job.yaml` | One-shot `alembic upgrade head` (not in kustomization; recreate per release). |

Every pod: `runAsNonRoot`, `readOnlyRootFilesystem`, `seccompProfile: RuntimeDefault`, `capabilities.drop: [ALL]`,
`allowPrivilegeEscalation: false`, requests/limits, startup + liveness (+ readiness) probes, no service-account token.

### Design decisions

- **Index cache = `emptyDir` with `sizeLimit`**, not a PVC. The cache is derived data and private to each pod; a
  ReadWriteOnce PVC cannot be shared across replicas/HPA scale-out and pins pods to a node, and RWX storage adds
  cost for no durability gain. A restart only costs a cold cache.
- **External managed PostgreSQL / Redis / object storage**; no MinIO, no default credentials in the manifests.
  NetworkPolicy egress to the data stores is by CIDR (`10.0.0.0/8` by default - tighten it).
- **Migrations run in a Job**, not in replicas (`OTFLENS_RUN_MIGRATIONS=false`), so concurrent pods never race on Alembic.
- Worker liveness uses `celery inspect ping` (cheap enough at 60 s intervals); `terminationGracePeriodSeconds: 120`
  lets running tasks finish.
- Anchors are intentionally avoided in the manifests for maximum tool compatibility.

## Deploy

```bash
# 1. prerequisites: ingress-nginx, cert-manager (+ ClusterIssuer), metrics-server, NetworkPolicy-capable CNI

# 2. edit deploy/k8s: image repo/tag (kustomization.yaml), host in ingress.yaml + configmap.yaml
kubectl apply -f deploy/k8s/namespace.yaml

# 3. create the secret out-of-band (see secret.example.yaml for the keys)
kubectl -n otflens create secret generic otflens-secrets --from-literal=secret-key="$(openssl rand -hex 32)" \
  --from-literal=bootstrap-admin-password="$(openssl rand -base64 24)" \
  --from-literal=database-url='postgresql+psycopg://USER:PASS@HOST:5432/otflens' \
  --from-literal=redis-url='rediss://:PASS@HOST:6379/0' \
  --from-literal=celery-broker-url='rediss://:PASS@HOST:6379/1'

# 4. migrate, then roll out
sed -i 's#backend:latest#backend:1.2.3#' deploy/k8s/migration-job.yaml   # use the release tag
kubectl -n otflens delete job otflens-migrate --ignore-not-found
kubectl apply -n otflens -f deploy/k8s/migration-job.yaml
kubectl -n otflens wait --for=condition=complete job/otflens-migrate --timeout=300s
kubectl apply -k deploy/k8s
kubectl -n otflens rollout status deploy/otflens-backend
```

Pin release tags with `cd deploy/k8s && kustomize edit set image ghcr.io/your-org/otf-lens/backend=ghcr.io/<owner>/<repo>/backend:1.2.3`.

## Operations

```bash
kubectl -n otflens get pods,hpa,pdb,ingress,networkpolicy
kubectl -n otflens logs deploy/otflens-backend --tail=100
kubectl -n otflens rollout undo deploy/otflens-backend   # image rollback (schema is NOT rolled back)
```

See `DEPLOYMENT.md` for TLS, upgrades/rollback and PostgreSQL backups.
