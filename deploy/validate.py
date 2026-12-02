#!/usr/bin/env python3
"""Static validation of OTF Lens deployment assets.

This is NOT a replacement for `helm lint`, `kubectl apply --dry-run`, `terraform validate` or
`docker compose config`; those run in CI (.github/workflows/ci.yml, job "deploy-config").
It only performs checks that need nothing but Python + PyYAML:

  * every YAML file parses (multi-document, Compose `!reset` / `!override` tags tolerated)
  * Helm: values/Chart files parse; template files have balanced `{{ }}` and block/end counts
    (templates are NOT rendered)
  * Kubernetes manifests: apiVersion/kind/name present, kustomization resources exist, the
    example Secret is not part of the kustomization, workload hardening fields are present
  * Compose: depends_on / network / volume references resolve
  * JSON (Grafana dashboard) parses and uses the expected metric names
  * Terraform / nginx: brace balance only (no semantic validation)
  * shell scripts: `bash -n` when bash is available

Usage:  python deploy/validate.py        (exit code 1 on any error)
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit("PyYAML is required: pip install pyyaml")

ROOT = Path(__file__).resolve().parent.parent
errors: list[str] = []
checked: dict[str, int] = {}


def err(path: Path, msg: str) -> None:
    errors.append(f"{path.relative_to(ROOT)}: {msg}")


def count(kind: str) -> None:
    checked[kind] = checked.get(kind, 0) + 1


class Loader(yaml.SafeLoader):
    """SafeLoader that tolerates Compose merge tags such as !reset and !override."""


def _any_tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)


Loader.add_multi_constructor("!", _any_tag)


def load_yaml(path: Path) -> list:
    try:
        docs = [d for d in yaml.load_all(path.read_text(encoding="utf-8"), Loader=Loader) if d is not None]
    except yaml.YAMLError as exc:
        err(path, f"YAML parse error: {exc}")
        return []
    count("yaml")
    return docs


def balanced(path: Path, text: str, open_c: str, close_c: str) -> None:
    depth = 0
    in_str = None
    for i, ch in enumerate(text):
        if in_str:
            if ch == in_str and text[i - 1] != "\\":
                in_str = None
            continue
        if ch == "#":
            continue
        if ch == open_c:
            depth += 1
        elif ch == close_c:
            depth -= 1
            if depth < 0:
                err(path, f"unbalanced '{close_c}'")
                return
    if depth != 0:
        err(path, f"unbalanced '{open_c}{close_c}' (depth {depth} at EOF)")


def strip_comment_lines(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


# ---------------------------------------------------------------- YAML everywhere
def yaml_files() -> list[Path]:
    files: list[Path] = []
    files += (ROOT / ".github" / "workflows").glob("*.y*ml")
    files += ROOT.glob("docker-compose*.yml")
    files += (ROOT / "deploy" / "k8s").glob("*.yaml")
    files += (ROOT / "deploy" / "monitoring").rglob("*.y*ml")
    files += [ROOT / "deploy" / "helm" / "otflens" / n for n in ("Chart.yaml", "values.yaml", "values-dev.yaml", "values-prod.yaml")]
    return sorted(set(p for p in files if p.exists()))


def check_yaml() -> None:
    for p in yaml_files():
        load_yaml(p)


# ---------------------------------------------------------------- Helm templates (syntax only)
def check_helm() -> None:
    tdir = ROOT / "deploy" / "helm" / "otflens" / "templates"
    block = re.compile(r"\{\{-?\s*(?:if|range|with|define|block)\b")
    end = re.compile(r"\{\{-?\s*end\b")
    for p in sorted(tdir.glob("*")):
        if p.suffix not in {".yaml", ".tpl", ".txt"}:
            continue
        text = p.read_text(encoding="utf-8")
        count("helm-template")
        if text.count("{{") != text.count("}}"):
            err(p, f"'{{{{' ({text.count('{{')}) and '}}}}' ({text.count('}}')}) counts differ")
        opens, ends = len(block.findall(text)), len(end.findall(text))
        if opens != ends:
            err(p, f"{opens} block openers (if/range/with/define) but {ends} 'end'")
    values = ROOT / "deploy" / "helm" / "otflens" / "values.yaml"
    docs = load_yaml(values)
    if docs:
        v = docs[0]
        for key in ("backend", "worker", "frontend", "ingress", "config", "secretKeys", "externalDatabase", "externalRedis"):
            if key not in v:
                err(values, f"missing top-level key '{key}'")
    # every .Values.<top>.<...> path referenced in templates should exist in values.yaml
    if docs:
        refs: set[str] = set()
        for p in tdir.glob("*"):
            refs.update(re.findall(r"\.Values\.([A-Za-z0-9_.]+)", p.read_text(encoding="utf-8")))
        for ref in sorted(refs):
            node, ok = docs[0], True
            for part in ref.split("."):
                if isinstance(node, dict) and part in node:
                    node = node[part]
                else:
                    ok = False
                    break
            if not ok and not ref.startswith(("config.extra",)):
                err(values, f"templates reference .Values.{ref} which is not defined in values.yaml")


# ---------------------------------------------------------------- Kubernetes
WORKLOADS = {"Deployment", "StatefulSet", "DaemonSet", "Job"}


def pod_spec(doc: dict) -> dict | None:
    spec = doc.get("spec", {})
    if doc.get("kind") == "Job" or doc.get("kind") in WORKLOADS:
        return spec.get("template", {}).get("spec")
    return None


def check_k8s() -> None:
    kdir = ROOT / "deploy" / "k8s"
    kust_path = kdir / "kustomization.yaml"
    kust = (load_yaml(kust_path) or [{}])[0]
    for res in kust.get("resources", []):
        if not (kdir / res).exists():
            err(kust_path, f"resource '{res}' does not exist")
        if "secret" in res.lower():
            err(kust_path, f"'{res}': secrets must not be part of the kustomization")
    for p in sorted(kdir.glob("*.yaml")):
        if p.name == "kustomization.yaml":
            continue
        for doc in load_yaml(p):
            count("k8s-object")
            for f in ("apiVersion", "kind"):
                if f not in doc:
                    err(p, f"object without {f}")
            if not doc.get("metadata", {}).get("name"):
                err(p, f"{doc.get('kind')} without metadata.name")
            if doc.get("kind") == "Secret":
                vals = {**(doc.get("stringData") or {}), **(doc.get("data") or {})}
                if p.name != "secret.example.yaml":
                    err(p, "Secret manifests other than secret.example.yaml are not allowed")
                elif not all("REPLACE" in v or "USER:PASSWORD" in v or "PASSWORD@" in v for v in vals.values()):
                    err(p, "secret.example.yaml must contain placeholders only")
            ps = pod_spec(doc)
            if ps is None:
                continue
            name = f"{doc['kind']}/{doc['metadata']['name']}"
            sc = ps.get("securityContext", {})
            if not sc.get("runAsNonRoot"):
                err(p, f"{name}: pod securityContext.runAsNonRoot missing")
            if sc.get("seccompProfile", {}).get("type") != "RuntimeDefault":
                err(p, f"{name}: seccompProfile RuntimeDefault missing")
            for c in ps.get("containers", []):
                csc = c.get("securityContext", {})
                if csc.get("allowPrivilegeEscalation") is not False:
                    err(p, f"{name}/{c['name']}: allowPrivilegeEscalation must be false")
                if csc.get("readOnlyRootFilesystem") is not True:
                    err(p, f"{name}/{c['name']}: readOnlyRootFilesystem must be true")
                if csc.get("capabilities", {}).get("drop") != ["ALL"]:
                    err(p, f"{name}/{c['name']}: capabilities.drop must be [ALL]")
                res = c.get("resources", {})
                if not res.get("requests") or not res.get("limits"):
                    err(p, f"{name}/{c['name']}: resources requests+limits required")
                if doc["kind"] == "Deployment":
                    for probe in ("livenessProbe", "startupProbe"):
                        if probe not in c:
                            err(p, f"{name}/{c['name']}: {probe} missing")
    ns = (load_yaml(kdir / "namespace.yaml") or [{}])[0]
    if ns.get("metadata", {}).get("labels", {}).get("pod-security.kubernetes.io/enforce") != "restricted":
        err(kdir / "namespace.yaml", "namespace must enforce Pod Security 'restricted'")


# ---------------------------------------------------------------- Compose
def check_compose() -> None:
    base_path = ROOT / "docker-compose.yml"
    base = (load_yaml(base_path) or [{}])[0]
    services = base.get("services", {})
    networks, volumes = set(base.get("networks", {})), set(base.get("volumes", {}))
    for name, svc in services.items():
        deps = svc.get("depends_on", {})
        for dep in deps if isinstance(deps, (list, dict)) else []:
            if dep not in services:
                err(base_path, f"{name}: depends_on unknown service '{dep}'")
        for n in svc.get("networks", []):
            if n not in networks:
                err(base_path, f"{name}: unknown network '{n}'")
        for v in svc.get("volumes", []):
            src = str(v).split(":")[0]
            if not src.startswith((".", "/")) and src not in volumes:
                err(base_path, f"{name}: unknown named volume '{src}'")
        if name in {"postgres", "redis", "minio", "backend", "frontend", "nginx", "worker"} and "healthcheck" not in svc:
            err(base_path, f"{name}: healthcheck missing")
    for name in ("postgres", "redis", "minio", "minio-init", "backend", "worker", "frontend", "nginx", "seed"):
        if name not in services:
            err(base_path, f"expected service '{name}' is missing")
    if "demo" not in services.get("seed", {}).get("profiles", []):
        err(base_path, "seed must be in profile 'demo'")
    for other in ("docker-compose.dev.yml", "docker-compose.prod.yml", "docker-compose.monitoring.yml"):
        doc = (load_yaml(ROOT / other) or [{}])[0]
        for name in doc.get("services", {}):
            if name not in services and other != "docker-compose.monitoring.yml":
                err(ROOT / other, f"override references unknown service '{name}'")
    prod = (load_yaml(ROOT / "docker-compose.prod.yml") or [{}])[0]
    for name in ("backend", "worker", "frontend", "nginx"):
        s = prod.get("services", {}).get(name, {})
        if s.get("read_only") is not True or s.get("cap_drop") != ["ALL"] or "no-new-privileges:true" not in s.get("security_opt", []):
            err(ROOT / "docker-compose.prod.yml", f"{name}: read_only / cap_drop ALL / no-new-privileges required")


# ---------------------------------------------------------------- JSON / dashboard
def check_dashboard() -> None:
    p = ROOT / "deploy" / "monitoring" / "grafana" / "dashboards" / "otflens.json"
    try:
        dash = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        err(p, f"JSON parse error: {exc}")
        return
    count("json")
    text = json.dumps(dash)
    for metric in (
        "otflens_http_requests_total", "otflens_http_request_seconds_bucket", "otflens_storage_reads_total",
        "otflens_storage_read_bytes_total", "otflens_storage_errors_total", "otflens_cache_events_total",
        "otflens_jobs_total", "otflens_jobs_running", "otflens_diagnostic_seconds_bucket",
        "otflens_diagnostic_findings_total", "otflens_manifest_reads_total",
    ):
        if metric not in text:
            err(p, f"dashboard does not use metric {metric}")
    ids = [x["id"] for x in dash.get("panels", [])]
    if len(ids) != len(set(ids)):
        err(p, "duplicate panel ids")


# ---------------------------------------------------------------- text-level checks
def check_braces() -> None:
    for p in sorted((ROOT / "deploy" / "terraform").rglob("*.tf")):
        count("terraform-file")
        text = strip_comment_lines(p.read_text(encoding="utf-8"))
        for o, c in (("{", "}"), ("[", "]"), ("(", ")")):
            balanced(p, text, o, c)
    nginx = list((ROOT / "deploy" / "nginx").rglob("*.conf")) + list((ROOT / "deploy" / "nginx").rglob("*.example"))
    for p in sorted(nginx):
        count("nginx-file")
        balanced(p, strip_comment_lines(p.read_text(encoding="utf-8")), "{", "}")


def check_shell() -> None:
    bash = shutil.which("bash")
    for p in (ROOT / "scripts" / "smoke-test.sh", ROOT / "backend" / "docker-entrypoint.sh"):
        if not p.exists():
            err(p, "file missing")
            continue
        if b"\r\n" in p.read_bytes():
            err(p, "CRLF line endings (use LF; see .gitattributes)")
        if bash:
            r = subprocess.run([bash, "-n", str(p)], capture_output=True, text=True)
            if r.returncode != 0:
                err(p, f"bash -n failed: {r.stderr.strip()}")
            else:
                count("shell-syntax")


def main() -> int:
    check_yaml()
    check_helm()
    check_k8s()
    check_compose()
    check_dashboard()
    check_braces()
    check_shell()
    print("Checked:", ", ".join(f"{v} {k}" for k, v in sorted(checked.items())))
    print("NOT checked here: Helm rendering, kubectl/kubeconform schema validation, terraform validate, "
          "docker compose config, image builds (run in CI).")
    if errors:
        print(f"\n{len(errors)} problem(s):")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("OK: no problems found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
