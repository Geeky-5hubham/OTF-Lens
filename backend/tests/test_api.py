from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from otflens.config import reset_settings_cache
from otflens.db.session import reset_db_caches

H = {"X-Requested-With": "otflens"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OTFLENS_DEMO_MODE", "true")
    monkeypatch.setenv("OTFLENS_DEMO_WAREHOUSE", str(tmp_path / "demo"))
    monkeypatch.setenv("OTFLENS_JOBS_MODE", "inline")
    monkeypatch.setenv("OTFLENS_LOGIN_RATE_LIMIT_PER_MINUTE", "1000")  # every test logs in; a fast run would otherwise trip the real limit
    reset_settings_cache()
    reset_db_caches()
    from otflens import cache
    from otflens.demo import seed
    from otflens.services import table_service

    cache.reset_cache_clients()
    table_service.handle_cache.clear()
    seed.generate(force=True)
    from otflens.api.app import create_app

    with TestClient(create_app()) as c:
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "admin-test-pass-1"})
        assert r.status_code == 200, r.text
        c.headers.update({"Authorization": f"Bearer {r.json()['access_token']}"})
        yield c
    reset_db_caches()


def _open(client, ident):
    cid = client.get("/api/v1/connections").json()["items"][0]["id"]
    r = client.post("/api/v1/tables/open", json={"connection_id": cid, "ident": ident})
    assert r.status_code == 200, r.text
    return r.json()["table_ref"], cid


def _wait(client, job_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/v1/jobs/{job_id}").json()
        if j["status"] in ("completed", "failed", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError("job timeout")


def test_health_ready_metrics_and_openapi(client):
    assert client.get("/healthz").json()["status"] == "ok"
    assert client.get("/readyz").status_code == 200
    assert "otflens_http_requests_total" in client.get("/metrics").text
    spec = client.get("/api/v1/openapi.json").json()
    assert "/api/v1/tables/{table_ref}/diagnostics" in spec["paths"]


def test_auth_required_and_error_format():
    from fastapi.testclient import TestClient as TC

    from otflens.api.app import create_app

    with TC(create_app()) as c:
        r = c.get("/api/v1/connections")
        assert r.status_code == 401
        body = r.json()["error"]
        assert body["code"] == "authentication_failed" and body["correlation_id"] and "hint" in body
        bad = c.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong-password-1"})
        assert bad.status_code == 401 and "password" in bad.json()["error"]["message"].lower()


def test_browse_catalog_and_open_table(client):
    cid = client.get("/api/v1/connections").json()["items"][0]["id"]
    conn = client.get(f"/api/v1/connections/{cid}").json()
    assert conn["is_demo"] and "secret" not in str(conn).lower().replace("secret_access_key_ref", "")
    ns = {n["name"] for n in client.get(f"/api/v1/connections/{cid}/namespaces").json()["items"]}
    assert {"sales", "telemetry", "crm", "legacy", "ops"} <= ns
    tbls = client.get(f"/api/v1/connections/{cid}/tables", params={"namespace": "sales"}).json()["items"]
    assert tbls[0]["ident"] == "sales.orders"
    ref, _ = _open(client, "sales.orders")
    ov = client.get(f"/api/v1/tables/{ref}").json()
    assert ov["table"]["format_version"] == 2 and ov["counters"]["snapshots"] >= 5
    assert ov["table"]["capabilities"]["uses_equality_deletes"] and ov["table"]["capabilities"]["has_partition_evolution"]


def test_metadata_explorer_flow(client):
    ref, _ = _open(client, "sales.orders")
    tree = client.get(f"/api/v1/tables/{ref}/tree", params={"node": "metadata"}).json()["nodes"]
    assert [n["id"] for n in tree][:2] == ["metadata-json", "schemas"]
    snaps = client.get(f"/api/v1/tables/{ref}/snapshots").json()
    sid = snaps["items"][0]["version_id"]
    detail = client.get(f"/api/v1/tables/{ref}/snapshots/{sid}").json()
    assert detail["manifest_count"] >= 1 and detail["raw"]["snapshot-id"]
    ml = client.get(f"/api/v1/tables/{ref}/snapshots/{sid}/manifests").json()
    assert ml["total"] >= 1
    entries = client.get(f"/api/v1/tables/{ref}/snapshots/{sid}/manifests/0/entries").json()
    assert entries["items"] and "entry_status" in entries["items"][0]
    graph = client.get(f"/api/v1/tables/{ref}/snapshots/graph").json()
    assert graph["edges"] and any(r["name"] == "staging" for r in graph["refs"])
    raw = client.get(f"/api/v1/tables/{ref}/raw", params={"node": f"snapshot:{sid}"}).json()
    assert raw["content"]["snapshot-id"] == int(sid)
    avro = client.get(f"/api/v1/tables/{ref}/raw", params={"node": "manifest:%s:0" % sid}).json()
    assert avro["content"]["record_count"] >= 1
    prev = client.get(f"/api/v1/tables/{ref}/raw", params={"node": "metalog:0"}).json()
    assert prev["kind"] == "previous metadata.json" and prev["content"]["format-version"] == 2 and prev["source"] != prev["content"]["location"]
    snaplog = client.get(f"/api/v1/tables/{ref}/raw", params={"node": "snaplog:0"}).json()
    assert snaplog["content"]["log_entry"]["snapshot-id"] and snaplog["kind"] == "snapshot-log entry"
    assert client.get(f"/api/v1/tables/{ref}/raw", params={"node": "prop:write.format.default"}).status_code in (200, 404)
    assert client.get(f"/api/v1/tables/{ref}/raw", params={"node": "metalog:9999"}).status_code == 404
    hist = client.get(f"/api/v1/tables/{ref}/schemas/history").json()["items"]
    assert {c["change"] for c in hist} >= {"renamed", "added"}
    specs = client.get(f"/api/v1/tables/{ref}/partition-specs").json()["items"]
    assert len(specs) == 2


def test_file_explorer_filters_groups_and_lineage(client):
    ref, _ = _open(client, "sales.orders")
    page = client.get(f"/api/v1/tables/{ref}/files", params={"limit": 3, "sort": "size", "desc": "true"}).json()
    assert len(page["items"]) == 3 and page["total"] >= 5
    eu = client.get(f"/api/v1/tables/{ref}/files", params={"partition": "region=EU", "content_type": "data"}).json()
    assert eu["total"] >= 2 and all("region=EU" in str(i["partition"]) or i["partition"].get("region") == "EU" for i in eu["items"])
    dels = client.get(f"/api/v1/tables/{ref}/files", params={"content_type": ["position_delete", "equality_delete"]}).json()
    assert dels["total"] == 2
    grouped = client.get(f"/api/v1/tables/{ref}/files", params={"group_by": "partition"}).json()
    assert grouped["grouped_by"] == "partition" and grouped["items"][0]["files"] >= 1
    bounds = client.get(f"/api/v1/tables/{ref}/files", params={"bounds_column": "order_id", "bounds_value": "1500", "content_type": "data"}).json()
    assert 0 < bounds["total"] < page["total"]
    path = page["items"][0]["path"]
    lin = client.get(f"/api/v1/tables/{ref}/files/lineage", params={"path": path}).json()
    assert lin["chain"][0]["metadata_file"] and lin["chain"][0]["manifest_list"]
    assert client.get(f"/api/v1/tables/{ref}/files/history", params={"path": path}).json()["live_in_snapshots"]
    csv = client.get(f"/api/v1/tables/{ref}/export/files.csv")
    assert csv.status_code == 200 and csv.text.splitlines()[0].startswith("path,file_type")


def test_readers_download_and_path_restrictions(client):
    ref, _ = _open(client, "sales.orders")
    f = client.get(f"/api/v1/tables/{ref}/files", params={"content_type": "data", "limit": 1}).json()["items"][0]["path"]
    pq = client.get(f"/api/v1/tables/{ref}/files/parquet", params={"path": f}).json()
    assert pq["num_rows"] > 0 and pq["row_groups"][0]["columns"][0]["encodings"]
    rows = client.get(f"/api/v1/tables/{ref}/files/parquet/rows", params={"path": f, "limit": 5, "columns": ["order_id"]}).json()
    assert rows["returned"] == 5
    d = client.get(f"/api/v1/tables/{ref}/files/download", params={"path": f})
    assert d.status_code == 200 and d.content[:4] == b"PAR1"
    # traversal and sibling-table access are blocked
    bad = client.get(f"/api/v1/tables/{ref}/files/download", params={"path": f.rsplit("/data/", 1)[0] + "/data/../../../etc/passwd"})
    assert bad.status_code == 403 and bad.json()["error"]["code"] == "path_not_authorized"
    other = f.replace("/sales/orders/", "/telemetry/events_stream/")
    assert client.get(f"/api/v1/tables/{ref}/files/download", params={"path": other}).status_code == 403
    dels = client.get(f"/api/v1/tables/{ref}/files", params={"content_type": "position_delete"}).json()["items"][0]["path"]
    pd = client.get(f"/api/v1/tables/{ref}/files/delete", params={"path": dels}).json()
    assert pd["kind"] == "position_deletes" and pd["total_rows"] == 5


def test_v3_deletion_vectors_via_api(client):
    ref, _ = _open(client, "crm.customers")
    dvs = client.get(f"/api/v1/tables/{ref}/files", params={"content_type": "deletion_vector"}).json()["items"]
    assert len(dvs) == 2
    res = client.get(f"/api/v1/tables/{ref}/files/delete", params={"path": dvs[0]["path"], "offset": dvs[0]["content_offset"], "length": dvs[0]["content_size_in_bytes"]}).json()
    assert res["crc32_valid"] and res["cardinality"] in (30, 3)
    pf = client.get(f"/api/v1/tables/{ref}/files/puffin", params={"path": dvs[0]["path"]}).json()
    assert pf["blobs"][0]["type"] == "deletion-vector-v1"


def test_diagnostics_job_with_sse_and_cancel_flow(client):
    ref, _ = _open(client, "ops.needs_attention")
    assert client.put("/api/v1/admin/settings", json={"thresholds": {"orphan_grace_hours": 0}}).status_code == 200
    job = client.post(f"/api/v1/tables/{ref}/diagnostics", json={"include_storage": True}).json()["job_id"]
    with client.stream("GET", f"/api/v1/jobs/{job}/events") as s:
        body = "".join(s.iter_text())
    assert "event: progress" in body and '"status": "completed"' in body
    res = _wait(client, job)["result"]
    ids = {f["finding_id"] for f in res["findings"] if f["status"] == "fail"}
    assert "STRUCT-004.live" in ids and "LAYOUT-006.orphans" in ids
    assert res["health"]["overall"] is not None and res["health"]["overall"] < 90
    latest = client.get(f"/api/v1/tables/{ref}/diagnostics/latest").json()
    assert latest["run_id"] and not latest["stale"]
    storage = client.get(f"/api/v1/tables/{ref}/storage/summary").json()
    assert storage["ready"] and storage["by_role"]["orphan"]["files"] == 2 and storage["by_role"]["missing"]["files"] == 1
    kids = client.get(f"/api/v1/tables/{ref}/storage/children", params={"role": "orphan"}).json()
    assert kids["ready"] and kids["total"] >= 1
    tm = client.get(f"/api/v1/tables/{ref}/storage/treemap").json()
    assert tm["root"]["files"] > 0
    cancelled = client.post(f"/api/v1/jobs/{job}/cancel").json()
    assert cancelled["cancel_requested"] is False  # already finished


def test_streaming_table_findings(client):
    ref, _ = _open(client, "telemetry.events_stream")
    out = client.post(f"/api/v1/tables/{ref}/diagnostics", json={"background": False, "include_storage": False}).json()
    fails = {f["finding_id"].split(".")[0] for f in out["findings"] if f["status"] == "fail"}
    assert {"SNAP-004", "LAYOUT-001", "STATS-003"} <= fails
    for f in out["findings"]:
        if f["status"] == "fail":
            assert f["recommendation"] and f["measured"] is not None


def test_diff_planners_analytics_and_teradata(client):
    ref, _ = _open(client, "sales.orders")
    snaps = client.get(f"/api/v1/tables/{ref}/snapshots", params={"limit": 100}).json()["items"]
    first, last = snaps[-1]["version_id"], snaps[0]["version_id"]
    d = client.get(f"/api/v1/tables/{ref}/diff/snapshots", params={"from_id": first, "to_id": last}).json()
    assert d["totals"]["added_data_files"] > 0 and d["schema_changes"]
    scan = client.post(f"/api/v1/tables/{ref}/planners/scan", json={"predicates": [{"column": "region", "op": "eq", "value": "EU"}]}).json()
    assert scan["skipped_by_partition"]["files"] >= 1 and scan["estimate"]
    ret = client.post(f"/api/v1/tables/{ref}/planners/retention", json={"min_snapshots_to_keep": 2, "max_snapshot_age_ms": 1}).json()
    assert ret["expire"] and ret["estimated_bytes_freed"] >= 0
    rs = client.post(f"/api/v1/tables/{ref}/planners/retention/rule-sets", json={"name": "aggressive", "rules": {"min_snapshots_to_keep": 1, "max_snapshot_age_ms": 1}}).json()
    rs2 = client.post(f"/api/v1/tables/{ref}/planners/retention/rule-sets", json={"name": "lenient", "rules": {"min_snapshots_to_keep": 10}}).json()
    cmp = client.post(f"/api/v1/tables/{ref}/planners/retention/compare", params={"a": rs["id"], "b": rs2["id"]}).json()
    assert cmp["comparison"]["only_in_a"]
    comp = client.post(f"/api/v1/tables/{ref}/planners/compaction", json={"target_bytes": 134217728, "min_input_files": 2}).json()
    assert comp["estimate"] and comp["rows"]
    impact = client.get(f"/api/v1/tables/{ref}/planners/delete-impact").json()
    assert impact["total_data_files_with_deletes"] >= 1
    an = client.get(f"/api/v1/tables/{ref}/analytics/files").json()
    assert sum(h["files"] for h in an["size_histogram"]) > 0
    assert client.get(f"/api/v1/tables/{ref}/analytics/growth").json()["series"]
    assert client.get(f"/api/v1/tables/{ref}/analytics/commits").json()["writers"]
    compat = client.get(f"/api/v1/tables/{ref}/teradata/compatibility").json()
    real = next(r for r in compat["releases"] if r["release"] == "vantagecloud-lake")
    assert all(f["status"] == "unknown" and f["requires_confirmation"] for f in real["features"])  # no invented claims
    demo = next(r for r in compat["releases"] if r["illustrative"])
    assert {f["status"] for f in demo["features"]} >= {"supported", "partial"}
    sql = client.get(f"/api/v1/tables/{ref}/sql", params={"engine": "spark", "snapshot_id": first}).json()
    texts = "\n".join(s.get("text") or s.get("comment") or "" for s in sql["snippets"])
    assert f"VERSION AS OF {first}" in texts and "audit-2026-10" in texts
    tera = client.get(f"/api/v1/tables/{ref}/sql", params={"engine": "teradata"}).json()
    assert any(not s["available"] for s in tera["snippets"])  # unverified syntax is not invented


def test_ddl_generation_is_safe(client):
    cid = client.get("/api/v1/connections").json()["items"][0]["id"]
    r = client.post("/api/v1/teradata/ddl", json={"connection_id": cid, "datalake_name": 'we"ird'}, headers=H)
    assert r.status_code == 200
    body = r.json()
    assert '"we""ird"' in body["script"] and "<SET_SECRET_ACCESS_KEY>" in body["script"]
    assert any("UNVERIFIED" in w for w in body["warnings"])


def test_connection_crud_secret_handling_and_rbac(client):
    r = client.post("/api/v1/connections", json={
        "name": "my-minio", "catalog_type": "path", "storage_type": "minio", "allowed_prefixes": ["s3://bucket/wh"],
        "storage_config": {"endpoint_url": "http://localhost:9000", "access_key_id": "AKIAABCDEFGHIJKLMNOP", "secret_access_key": "super-secret-value"}})
    assert r.status_code == 201, r.text
    dumped = r.text + client.get("/api/v1/connections").text
    assert "super-secret-value" not in dumped and "AKIAABCDEFGHIJKLMNOP" not in dumped
    assert r.json()["storage_config"]["secret_access_key_ref"].startswith("secret://")
    cid = r.json()["id"]
    bad = client.post("/api/v1/connections", json={"name": "bad", "catalog_type": "rest", "catalog_config": {"uri": "http://169.254.169.254/"}})
    assert bad.status_code == 403 and bad.json()["error"]["code"] == "endpoint_blocked"
    # viewer cannot download or run planners
    client.post("/api/v1/admin/users", json={"username": "vera", "password": "viewer-pass-1", "role": "viewer"})
    v = client.post("/api/v1/auth/login", json={"username": "vera", "password": "viewer-pass-1"}).json()["access_token"]
    ref, _ = _open(client, "sales.orders")
    f = client.get(f"/api/v1/tables/{ref}/files", params={"content_type": "data", "limit": 1}).json()["items"][0]["path"]
    vh = {"Authorization": f"Bearer {v}"}
    assert client.get(f"/api/v1/tables/{ref}/files/download", params={"path": f}, headers=vh).status_code == 403
    assert client.post(f"/api/v1/tables/{ref}/planners/scan", json={"predicates": []}, headers=vh).status_code == 403
    assert client.get(f"/api/v1/tables/{ref}", headers=vh).status_code == 200
    assert client.get("/api/v1/admin/users", headers=vh).status_code == 403
    # private connection is invisible to others
    assert client.get(f"/api/v1/connections/{cid}", headers=vh).status_code == 404
    audit = client.get("/api/v1/admin/audit", params={"action": "connection"}).json()
    assert any(a["action"] == "connection.create" for a in audit["items"])
    assert "super-secret-value" not in str(audit)
    assert client.delete(f"/api/v1/connections/{cid}").status_code == 204


def test_cookie_auth_requires_csrf_header(client):
    from fastapi.testclient import TestClient as TC

    from otflens.api.app import create_app

    with TC(create_app()) as c:
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "admin-test-pass-1"})
        assert r.status_code == 200 and "otflens_session" in r.cookies
        assert c.post("/api/v1/favorites", json={"table_ref": "x"}).status_code == 403
        assert c.post("/api/v1/favorites", json={"table_ref": "x"}, headers=H).status_code == 201


def test_reports_exports_golden_investigations(client):
    ref, _ = _open(client, "sales.orders")
    job = client.post(f"/api/v1/tables/{ref}/reports", json={"format": "html"}).json()["job_id"]
    res = _wait(client, job)
    assert res["status"] == "completed", res
    html = client.get(f"/api/v1/artifacts/{res['result']['artifact']}").text
    assert "<svg" in html and "OTF Lens report" in html and "http://" not in html.replace("http://www.w3.org", "")
    pdf_job = client.post(f"/api/v1/tables/{ref}/reports", json={"format": "pdf", "include_storage": False}).json()["job_id"]
    pdf = _wait(client, pdf_job)
    assert pdf["status"] == "completed", pdf
    assert client.get(f"/api/v1/artifacts/{pdf['result']['artifact']}").content[:5] == b"%PDF-"
    zjob = _wait(client, client.post(f"/api/v1/tables/{ref}/export/zip", params={"include_diagnostics": "false"}).json()["job_id"])
    import io
    import zipfile

    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/v1/artifacts/{zjob['result']['artifact']}").content))
    assert {"metadata.json", "snapshots.csv", "files-current-snapshot.csv", "connection.sanitized.json"} <= set(z.namelist())
    assert any(n.startswith("manifests/") for n in z.namelist())
    assert client.get("/api/v1/artifacts/../../etc/passwd").status_code in (404, 422)
    g = client.post(f"/api/v1/tables/{ref}/golden", params={"name": "orders-baseline"}).json()
    assert "tables" not in g and "table-uuid" not in str(g)
    same = client.post(f"/api/v1/tables/{ref}/golden/compare", json={"name": "orders-baseline"}).json()
    assert same["matches"] is True
    g["counts"]["snapshots"] += 1
    diff = client.post(f"/api/v1/tables/{ref}/golden/compare", json={"golden": g}).json()
    assert not diff["matches"] and diff["differences"][0]["path"] == "counts.snapshots"
    inv = client.post("/api/v1/investigations", json={"name": "why big", "table_ref": ref, "notes": "n", "shared": True, "filters": {"partition": "EU"}}).json()
    assert client.get(f"/api/v1/investigations/{inv['id']}").json()["filters"] == {"partition": "EU"}
    assert any(a["action"] == "investigation.share" for a in client.get("/api/v1/admin/audit").json()["items"])


def test_freshness_and_refresh_detects_new_metadata(client, tmp_path):
    ref, _ = _open(client, "legacy.web_logs")
    assert client.get(f"/api/v1/tables/{ref}/freshness").json()["stale"] is False
    # a writer commits a new snapshot -> newer metadata version appears
    from datetime import date

    import pyarrow as pa

    from otflens.demo.fixtures import DataFileSpec, IcebergFixtureTable, LocalWriter
    from otflens.formats.iceberg.plugin import find_latest_metadata  # noqa: F401
    from otflens.storage.paths import local_to_uri

    loc = local_to_uri(str(tmp_path / "demo" / "legacy" / "web_logs"))
    meta_dir = tmp_path / "demo" / "legacy" / "web_logs" / "metadata"
    v = max(int(p.name[1:].split(".")[0]) for p in meta_dir.glob("v*.metadata.json"))
    import json

    md = json.loads((meta_dir / f"v{v}.metadata.json").read_text())
    md["last-updated-ms"] += 1000
    (meta_dir / f"v{v + 1}.metadata.json").write_text(json.dumps(md))
    (meta_dir / "version-hint.text").write_text(str(v + 1))
    fr = client.get(f"/api/v1/tables/{ref}/freshness").json()
    assert fr["stale"] is True and fr["latest_metadata_version"] == v + 1 and "refresh" in fr["message"].lower()
    rf = client.post(f"/api/v1/tables/{ref}/refresh", headers=H).json()
    assert rf["changed"] and client.get(f"/api/v1/tables/{ref}/freshness").json()["stale"] is False
    _ = (date, pa, DataFileSpec, IcebergFixtureTable, LocalWriter, loc)


def test_admin_settings_and_compat_rules_override(client):
    s = client.put("/api/v1/admin/settings", json={"max_row_preview": 7, "thresholds": {"small_file_bytes": 1024}}).json()
    assert s["max_row_preview"] == 7 and s["thresholds"]["small_file_bytes"] == 1024
    assert client.put("/api/v1/admin/settings", json={"max_row_preview": 0}).status_code == 422
    assert client.put("/api/v1/admin/settings", json={"thresholds": {"nope": 1}}).status_code == 422
    ref, _ = _open(client, "sales.orders")
    f = client.get(f"/api/v1/tables/{ref}/files", params={"content_type": "data", "limit": 1}).json()["items"][0]["path"]
    assert client.get(f"/api/v1/tables/{ref}/files/parquet/rows", params={"path": f, "limit": 100}).json()["limit"] == 7
    doc = client.get("/api/v1/admin/config-documents/teradata_compat").json()
    assert doc["source"] == "packaged-default"
    new = doc["text"].replace("illustrative-demo:\n    iceberg_v1:", "illustrative-demo:\n    iceberg_v1:", 1)
    new += "\n"
    assert client.put("/api/v1/admin/config-documents/teradata_compat", json={"text": new}).status_code == 200
    assert client.get("/api/v1/admin/config-documents/teradata_compat").json()["source"] == "admin-override"
    invalid = doc["text"].replace("status: supported, requires_confirmation: false, source: \"illustrative\"", "status: supported, requires_confirmation: false", 1)
    assert client.put("/api/v1/admin/config-documents/teradata_compat", json={"text": invalid}).status_code == 422  # claim without source
    assert client.delete("/api/v1/admin/config-documents/teradata_compat").status_code == 204


def test_capabilities_and_missing_table_errors(client):
    caps = client.get("/api/v1/capabilities").json()
    assert any(f["format"] == "iceberg" and f["status"] == "supported" for f in caps["formats"])
    assert any(f["format"] == "delta" and f["status"] == "supported" for f in caps["formats"])
    assert any(f["format"] == "hudi" and f["status"] == "contract-only" for f in caps["formats"])
    cid = client.get("/api/v1/connections").json()["items"][0]["id"]
    r = client.post("/api/v1/tables/open", json={"connection_id": cid, "ident": "sales.nope"})
    assert r.status_code == 404 and r.json()["error"]["hint"]
    t = client.post(f"/api/v1/connections/{cid}/test", json={}, headers=H).json()
    assert [s["stage"] for s in t["stages"]] == ["catalog", "storage", "metadata", "manifests", "data_files"] and t["ok"]


def test_file_tree_and_assistant_endpoints(client):
    ref, _ = _open(client, "sales.orders")
    root = client.get(f"/api/v1/tables/{ref}/file-tree").json()
    assert root["nodes"][0]["kind"] == "metadata-file"
    ml = client.get(f"/api/v1/tables/{ref}/file-tree", params={"node": "meta"}).json()["nodes"][0]
    assert ml["kind"] == "manifest-list"
    mans = client.get(f"/api/v1/tables/{ref}/file-tree", params={"node": ml["id"], "limit": 2}).json()
    assert mans["has_more"] and mans["total"] > 2
    files = client.get(f"/api/v1/tables/{ref}/file-tree", params={"node": mans["nodes"][0]["id"]}).json()
    assert files["nodes"] and files["nodes"][0]["kind"] in ("data-file", "delete-file")
    assert client.get(f"/api/v1/tables/{ref}/file-tree", params={"node": "bogus:1"}).status_code == 404

    st = client.get(f"/api/v1/tables/{ref}/assistant/status").json()
    assert st["mode"] == "rules"
    snaps = client.get(f"/api/v1/tables/{ref}/snapshots", params={"limit": 100}).json()["items"]
    first, last = snaps[-1]["version_id"], snaps[0]["version_id"]
    a = client.post(f"/api/v1/tables/{ref}/assistant", json={"message": f"What changed between {first} and {last}?"}, headers=H).json()
    assert a["intent"] == "diff" and f"{first} \u2192 {last}" in a["answer"] and a["sources"]
    h = client.post(f"/api/v1/tables/{ref}/assistant", json={"message": "is this table healthy?", "history": [{"role": "user", "content": "hi"}]}, headers=H).json()
    assert h["intent"] == "health" and "/100" in h["answer"]
    assert client.post(f"/api/v1/tables/{ref}/assistant", json={"message": ""}, headers=H).status_code == 422
    assert client.post(f"/api/v1/tables/{ref}/assistant", json={"message": "x", "history": [{"role": "system", "content": "x"}]}, headers=H).status_code == 422
    audit = client.get("/api/v1/admin/audit", params={"action": "assistant"}).json()["items"]
    assert audit and audit[0]["details"]["intent"] in ("diff", "health")


def test_llm_status_and_admin_connectivity_test(client, monkeypatch):
    from otflens.services.llm import LlmTurn, ToolCall

    ref, _ = _open(client, "sales.orders")
    assert client.get(f"/api/v1/tables/{ref}/assistant/status").json()["mode"] == "rules"
    r = client.post("/api/v1/admin/assistant/test", headers=H)
    assert r.status_code == 502 and r.json()["error"]["code"] == "llm_error" and "OTFLENS_LLM_MODEL" in r.json()["error"]["hint"]

    monkeypatch.setenv("OTFLENS_LLM_PROVIDER", "bedrock")
    monkeypatch.setenv("OTFLENS_LLM_MODEL", "us.anthropic.claude-3-5-sonnet-20241022-v2:0")
    from otflens.config import reset_settings_cache

    reset_settings_cache()

    class Fake:
        provider, model = "bedrock", "us.anthropic.claude-3-5-sonnet-20241022-v2:0"

        def __init__(self):
            self.n = 0

        def chat(self, system, messages, tools):
            self.n += 1
            if any("toolResult" in b for m in messages for b in m["content"]):
                return LlmTurn(text="The table has several snapshots.")
            return LlmTurn(tool_calls=[ToolCall("c1", "list_snapshots", {"limit": 3})], stop="tool_use")

    monkeypatch.setattr("otflens.services.llm.make_client", lambda resolve=None, settings=None: Fake())
    monkeypatch.setattr("otflens.services.assistant.make_client", lambda resolve=None, settings=None: Fake())
    st = client.get(f"/api/v1/tables/{ref}/assistant/status").json()
    assert st["mode"] == "llm" and st["provider"] == "bedrock"
    ok = client.post("/api/v1/admin/assistant/test", headers=H).json()
    assert ok["ok"] and ok["provider"] == "bedrock" and ok["tool_use_supported"] is True
    a = client.post(f"/api/v1/tables/{ref}/assistant", json={"message": "summarise the history"}, headers=H).json()
    assert a["mode"] == "llm" and a["answer"].startswith("The table") and [t["tool"] for t in a["tool_trace"]] == ["list_snapshots"]
    audit = client.get("/api/v1/admin/audit", params={"action": "assistant"}).json()["items"]
    assert audit[0]["details"]["tools"] == ["list_snapshots"] and audit[0]["details"]["mode"] == "llm"
    viewer_pw = "viewer-pass-1"
    client.post("/api/v1/admin/users", json={"username": "vic", "password": viewer_pw, "role": "viewer"})
    v = client.post("/api/v1/auth/login", json={"username": "vic", "password": viewer_pw}).json()["access_token"]
    assert client.post("/api/v1/admin/assistant/test", headers={"Authorization": f"Bearer {v}"}).status_code == 403
