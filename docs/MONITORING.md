# Monitoring OTF Lens

Metrics (Prometheus), dashboards (Grafana) and optional traces/metrics via OpenTelemetry.

> **Validation status.** Prometheus, Grafana and the collector were **not run**. Locally verified: all monitoring
> YAML and the dashboard JSON parse, and the dashboard uses every metric listed below (`deploy/validate.py`).
> PromQL expressions were written by hand and not executed against real data; check the panels once the stack
> is up, and adjust label names if your build differs.

## Quick start (Compose)

```bash
docker compose -f docker-compose.yml -f docker-compose.monitoring.yml up -d --build
```

- Grafana <http://localhost:3000> (`admin` / `GRAFANA_ADMIN_PASSWORD`, dev default `grafana-dev-password-INSECURE` - change it)
- Prometheus <http://localhost:9090>; targets: `backend:8000/metrics`

```mermaid
flowchart LR
  be[backend /metrics] --> prom[(Prometheus)]
  prom --> graf[Grafana<br/>provisioned dashboard]
  prom --> alerts[alerts.yml]
  app[backend / worker] -- OTLP :4317 --> otel[OTel Collector] --> out[debug log / your OTLP backend]
```

`/metrics` is **not** reachable through the public nginx (404); Prometheus scrapes the backend on the internal
network. On Kubernetes, allow the `monitoring` namespace in the NetworkPolicy (already done) and scrape pods via the
`prometheus.io/*` annotations (see the commented `otflens-k8s` job in `deploy/monitoring/prometheus.yml`), or
write a `ServiceMonitor`/`PodMonitor` if you run the Prometheus Operator.

## Metrics

| Metric | Labels | Meaning |
| --- | --- | --- |
| `otflens_http_requests_total` | `method`, `route`, `status` | API requests |
| `otflens_http_request_seconds_bucket` | `le`, (`route`) | API latency histogram |
| `otflens_storage_reads_total` | `op`, `scheme` | object-store / filesystem reads |
| `otflens_storage_read_bytes_total` | - | bytes read |
| `otflens_storage_errors_total` | - (`op`, `scheme` used if present) | read failures |
| `otflens_cache_events_total` | `cache`, `result` | cache hit/miss/... |
| `otflens_jobs_total` | `kind`, `status` | finished jobs |
| `otflens_jobs_running` | - | jobs currently running |
| `otflens_diagnostic_seconds_bucket` | `le` | diagnostic duration histogram |
| `otflens_diagnostic_findings_total` | `diagnostic`, `severity` | findings produced |
| `otflens_manifest_reads_total` | - | table-format manifest reads |

Limitation: only the API process exposes `/metrics` in this deployment layer. With `JOBS_MODE=celery`, counters that are
incremented inside worker processes (jobs, diagnostics, storage reads performed by tasks) are **not scraped** unless the
application exposes a worker metrics port or uses a multiprocess/pushgateway approach - that is an application decision;
add a scrape job when it exists.

## Dashboard (`deploy/monitoring/grafana/dashboards/otflens.json`)

Provisioned automatically (`provisioning/dashboards/dashboards.yml`, datasource uid `prometheus`). Sections:
**HTTP API** (rate, 5xx ratio, p50/p95/p99, per-route latency), **Storage & caches** (reads, throughput, errors, hit
ratio, manifest reads), **Jobs & diagnostics** (completions, running, duration, findings by severity).
Import manually via Grafana -> Dashboards -> Import if you do not use provisioning.

## Alerts (`deploy/monitoring/alerts.yml`)

API target down, 5xx ratio > 5% (10 min), p95 > 3 s, storage errors, repeated job failures. Route them with
Alertmanager (not included).

## OpenTelemetry

Set `OTFLENS_OTEL_ENDPOINT` (the monitoring overlay points it to `http://otel-collector:4317`). The collector config
(`deploy/monitoring/otel-collector.yaml`) accepts OTLP gRPC/HTTP, applies memory limiting and batching, prints traces
with the `debug` exporter and exposes OTLP metrics on `:8889` for Prometheus. Add an exporter (Tempo, Jaeger, a vendor
OTLP endpoint) under `exporters:` and reference it in `service.pipelines.traces`. On Kubernetes, run the collector as a
Deployment/DaemonSet and set `config.otelEndpoint` in the Helm values; allow the egress in NetworkPolicy.
