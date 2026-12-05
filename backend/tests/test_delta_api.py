"""Delta Lake through the HTTP API: opening, shared layout routes, Delta routes, guards for Iceberg-only routes, jobs and permissions."""

from __future__ import annotations

import json
import time
import warnings

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from conftest import build_v2_table, storage_for
from delta_fixtures import add_deletion_vector, build_delta_table, current_adds, rows
from deltalake import write_deltalake
from fastapi.testclient import TestClient

from otflens.config import reset_settings_cache
from otflens.db.session import reset_db_caches
from otflens.storage.paths import local_to_uri

warnings.simplefilter("ignore", DeprecationWarning)
H = {"X-Requested-With": "otflens"}


@pytest.fixture
def api(tmp_path, wh, monkeypatch):
    monkeypatch.setenv("OTFLENS_JOBS_MODE", "inline")
    monkeypatch.setenv("OTFLENS_LOGIN_RATE_LIMIT_PER_MINUTE", "1000")
    reset_settings_cache()
    reset_db_caches()
    from otflens import cache
    from otflens.services import table_service

    cache.reset_cache_clients()
    table_service.handle_cache.clear()
    from otflens.api.app import create_app

    with TestClient(create_app()) as c:
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "admin-test-pass-1"})
        assert r.status_code == 200, r.text
        c.headers.update({"Authorization": "Bearer " + r.json()["access_token"]})
        made = c.post("/api/v1/connections", json={"name": "local-lake", "shared": True, "catalog_type": "path", "storage_type": "local",
                                                    "storage_config": {"root": str(wh)}, "allowed_prefixes": [local_to_uri(str(wh))]})
        assert made.status_code == 201, made.text
        c.conn_id = made.json()["id"]  # type: ignore[attr-defined]
        yield c
    reset_db_caches()


def open_table(api, location: str) -> str:
    r = api.post("/api/v1/tables/open", json={"connection_id": api.conn_id, "ident": location}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()["table_ref"]


@pytest.fixture
def delta(api, wh):
    fx = build_delta_table(wh, "events")
    return fx, open_table(api, fx.uri)


def d(ref: str, path: str = "") -> str:
    return f"/api/v1/delta/{ref}{path}"


def wait(api, job_id: str, timeout: float = 60) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        j = api.get(f"/api/v1/jobs/{job_id}").json()
        if j["status"] in ("completed", "failed", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError("job timeout")


# ------------------------------------------------------------------ opening and shared routes
def test_a_delta_table_opens_by_location_with_format_aware_metadata(api, delta):
    fx, ref = delta
    ov = api.get(f"/api/v1/tables/{ref}").json()
    assert ov["table"]["format"] == "delta" and ov["table"]["location"] == fx.uri and ov["table"]["capabilities"]["supports"] == ["delta_explorer", "diagnostics"]
    assert ov["table"]["capabilities"]["uses_deletion_vectors"] and ov["counters"]["snapshots"] == 7 and ov["counters"]["delete_files"] == 2
    assert ov["current_snapshot"]["id"] == "6" and ov["table"]["current_version_id"] == "6"
    caps = api.get("/api/v1/capabilities").json()
    assert next(f for f in caps["formats"] if f["format"] == "delta")["status"] == "supported"
    assert next(f for f in caps["formats"] if f["format"] == "hudi")["status"] == "contract-only"


def test_the_version_picker_lists_delta_versions(api, delta):
    _, ref = delta
    snaps = api.get(f"/api/v1/tables/{ref}/snapshots", params={"limit": 3}).json()
    assert [s["version_id"] for s in snaps["items"]] == ["6", "5", "4"] and snaps["total"] == 7
    assert snaps["items"][0]["is_current"] and snaps["items"][0]["refs"] == [] and snaps["items"][0]["operation"] == "DELETE"
    assert len(api.get(f"/api/v1/tables/{ref}/snapshots", params={"operation": "WRITE"}).json()["items"]) == 4


def test_freshness_detects_a_new_commit_and_refresh_loads_it(api, delta):
    fx, ref = delta
    fresh = api.get(f"/api/v1/tables/{ref}/freshness").json()
    assert fresh["stale"] is False and fresh["loaded_metadata_version"] == fresh["latest_metadata_version"] == 6 and fresh["current_metadata_file"] == f"{6:020d}.json"
    write_deltalake(str(fx.path), rows(5000, 3, "EU"), mode="append")
    stale = api.get(f"/api/v1/tables/{ref}/freshness").json()
    assert stale["stale"] is True and stale["latest_metadata_version"] == 7 and "newer table version" in stale["message"]
    res = api.post(f"/api/v1/tables/{ref}/refresh", headers=H).json()
    assert res["refreshed"] and res["changed"] and res["metadata_location"].endswith(f"{7:020d}.json")
    assert api.get(f"/api/v1/tables/{ref}/freshness").json()["stale"] is False
    assert api.get(d(ref, "/summary")).json()["counters"]["latest_version"] == 7


def test_tables_open_through_a_catalog_style_identifier_are_not_confused_with_locations(api, wh):
    fx = build_delta_table(wh, "second", dv=False, checkpoint=False)
    ref = open_table(api, fx.uri)
    assert api.get(d(ref, "/summary")).json()["table"]["name"] == "second"


# ------------------------------------------------------------------ delta routes
def test_summary_versions_schema_and_version_detail(api, delta):
    _, ref = delta
    s = api.get(d(ref, "/summary")).json()
    assert s["protocol"]["reader_features"] == ["deletionVectors"] and s["counters"]["total_records"] == 105 and s["log"]["latest_checkpoint"] == 4
    v = api.get(d(ref, "/versions"), params={"limit": 2}).json()
    assert [i["version_id"] for i in v["items"]] == ["6", "5"] and v["total"] == 7
    detail = api.get(d(ref, "/versions/5")).json()
    assert detail["commit_info"]["operation"] == "DELETE" and detail["action_counts"]["add"] == 1 and detail["raw_actions"]
    assert api.get(d(ref, "/versions/99")).status_code == 422
    assert api.get(d(ref, "/versions/5"), params={"file_limit": 0}).status_code == 422
    schema = api.get(d(ref, "/schema")).json()
    assert [f["name"] for f in schema["items"][0]["fields"]] == ["id", "region", "amount", "status"] and schema["items"][0]["partition_columns"] == ["region"]


def test_file_explorer_detail_and_footer(api, delta):
    fx, ref = delta
    files = api.get(d(ref, "/files"), params={"has_deletion_vector": "true", "sort": "deleted_rows", "desc": "true"}).json()
    assert files["total"] == 2 and files["items"][0]["deleted_rows"] == 3 and files["version"] == "6"
    grouped = api.get(d(ref, "/files"), params={"group_by": "partition"}).json()
    assert {g["key"] for g in grouped["items"]} == {"region=EU", "region=US", "region=AP"}
    assert api.get(d(ref, "/files"), params={"group_by": "nope"}).status_code == 422
    assert api.get(d(ref, "/files"), params={"version": "0"}).json()["total"] == 2
    path = files["items"][0]["path"]
    detail = api.get(d(ref, "/files/detail"), params={"path": path}).json()
    assert detail["state"] == "live" and detail["storage"]["exists"] and detail["file"]["deletion_vector"]["cardinality"] == 3
    assert api.get(d(ref, "/files/detail"), params={"path": "ghost.parquet"}).status_code == 404
    footer = api.get(d(ref, "/files/parquet"), params={"path": path}).json()
    assert footer["num_rows"] > 0 and footer["row_groups"]
    outside = api.get(d(ref, "/files/parquet"), params={"path": local_to_uri(str(fx.path.parent / "other" / "x.parquet"))})
    assert outside.status_code == 403 and outside.json()["error"]["code"] == "path_not_authorized"


def test_vector_content_versions_limits_integrity_and_row_groups(api, wh):
    table = wh / "vector-content"
    write_deltalake(str(table), pa.table({"id": range(120), "name": [f"v{i}" for i in range(120)]}))
    path = next(iter(current_adds(table)))
    pq.write_table(pa.table({"id": range(120), "name": [f"v{i}" for i in range(120)]}), table / path, row_group_size=20)
    first = add_deletion_vector(table, path, [1, 21, 41], inline=True)
    second = add_deletion_vector(table, path, list(range(0, 120, 2)))
    ref = open_table(api, local_to_uri(str(table)))
    old = api.get(d(ref, "/deletion-vectors/rows"), params={"path": path, "version": first})
    assert old.status_code == 200, old.text
    assert [r["position"] for r in old.json()["rows"]] == [1, 21, 41]
    assert [r["values"]["id"] for r in old.json()["rows"]] == [1, 21, 41]
    assert api.get(d(ref, "/deletion-vectors/bytes"), params={"path": path, "version": first}).json()["kind"] == "inline bitmap payload"
    latest = api.get(d(ref, "/deletion-vectors/rows"), params={"path": path, "version": second})
    assert latest.status_code == 200, latest.text
    assert len(latest.json()["rows"]) == 50 and latest.json()["truncated"] and latest.json()["total_deleted"] == 60
    assert [r["values"]["id"] for r in latest.json()["rows"]] == list(range(0, 100, 2))
    assert api.get(d(ref, "/deletion-vectors/inspect"), params={"path": path, "version": first}).json()["decoded"]["cardinality"] == 3
    with TestClient(api.app) as anonymous:
        for endpoint in ("bytes", "rows"):
            assert anonymous.get(d(ref, "/deletion-vectors/" + endpoint), params={"path": path}).status_code == 401


@pytest.mark.parametrize("positions,corrupt", [([0], True), ([500], False)])
def test_vector_rows_reject_inconsistent_or_out_of_range_bitmap(api, wh, positions, corrupt):
    table = wh / "invalid-vector"
    write_deltalake(str(table), pa.table({"id": range(10)}))
    path = next(iter(current_adds(table)))
    add_deletion_vector(table, path, positions, corrupt_crc=corrupt)
    ref = open_table(api, local_to_uri(str(table)))
    result = api.get(d(ref, "/deletion-vectors/rows"), params={"path": path})
    assert result.status_code == 422, result.text


def test_vector_rows_use_versioned_column_mapping_and_bound_output(api, wh):
    table = wh / "mapped-vector"
    write_deltalake(str(table), pa.table({"logical_id": [7, 8], "text": ["a", "b"]}))
    path = next(iter(current_adds(table)))
    pq.write_table(pa.table({"physical-id": [7, 8], "text": ["a", "b" * (1024 * 1024 + 1)]}), table / path, row_group_size=1)
    log = table / "_delta_log" / f"{0:020d}.json"
    actions = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    metadata = next(action["metaData"] for action in actions if "metaData" in action)
    schema = json.loads(metadata["schemaString"])
    schema["fields"][0]["metadata"]["delta.columnMapping.physicalName"] = "physical-id"
    metadata["schemaString"] = json.dumps(schema)
    log.write_text("\n".join(json.dumps(action) for action in actions), encoding="utf-8")
    add_deletion_vector(table, path, [0, 1])
    ref = open_table(api, local_to_uri(str(table)))
    response = api.get(d(ref, "/deletion-vectors/rows"), params={"path": path})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["rows"] == [{"position": 0, "values": {"logical_id": 7, "text": "a"}}]
    assert result["truncated"] and result["output_limit_reached"]


def test_deletion_vectors_compare_analytics_and_storage(api, delta):
    _, ref = delta
    log = api.get(d(ref, "/log")).json()
    assert log["summary"]["commits"] == 7 and log["summary"]["latest_checkpoint"] == 4 and any(i["kind"] == "last_checkpoint" for i in log["items"])
    commit_file = api.get(d(ref, "/log/file"), params={"name": f"{5:020d}.json"}).json()
    assert commit_file["content_type"] == "actions" and commit_file["action_counts"]["remove"] == 1
    checkpoint = api.get(d(ref, "/log/file"), params={"name": f"{4:020d}.checkpoint.parquet", "limit": 10}).json()
    assert checkpoint["content_type"] == "checkpoint" and checkpoint["action_counts"]["add"] == 5 and len(checkpoint["rows"]) == checkpoint["rows_total"] == 8 and not checkpoint["truncated"]
    assert len(api.get(d(ref, "/log/file"), params={"name": f"{4:020d}.checkpoint.parquet", "limit": 3}).json()["rows"]) == 3
    assert api.get(d(ref, "/log/file"), params={"name": "../x"}).status_code == 422
    assert api.get(d(ref, "/log/file"), params={"name": f"{99:020d}.json"}).status_code == 404
    assert api.get(d(ref, "/log/file"), params={"name": f"{5:020d}.json", "limit": 0}).status_code == 422
    dvs = api.get(d(ref, "/deletion-vectors")).json()
    assert dvs["files_with_vectors"] == 2 and dvs["deleted_rows"] == 5
    for item in dvs["items"]:
        preview = api.get(d(ref, "/deletion-vectors/rows"), params={"path": item["path"], "version": "6"})
        assert preview.status_code == 200
        assert len(preview.json()["rows"]) == item["deleted_rows"]
        assert all("id" in row["values"] for row in preview.json()["rows"])
        raw = api.get(d(ref, "/deletion-vectors/bytes"), params={"path": item["path"], "version": "6"})
        assert raw.status_code == 200 and raw.json()["hex"] and raw.json()["shown_bytes"] > 0
    assert api.get(d(ref, "/deletion-vectors/rows"), params={"path": dvs["items"][0]["path"], "version": "0"}).status_code == 404
    assert api.get(d(ref, "/deletion-vectors/bytes"), params={"path": "../other"}).status_code == 404
    inspected = api.get(d(ref, "/deletion-vectors/inspect"), params={"path": dvs["items"][0]["path"]}).json()
    assert inspected["decoded"]["healthy"] and inspected["decoded"]["cardinality"] == 3 and inspected["decoded"]["ranges"] == [[0, 2]]
    assert api.get(d(ref, "/deletion-vectors/inspect"), params={"path": "x"}).status_code == 404
    cmp_ = api.get(d(ref, "/compare"), params={"from_version": "3", "to_version": "6"}).json()
    assert cmp_["totals"]["delta"]["deleted_rows"] == 5 and cmp_["operations_between"] == {"DELETE": 3}
    assert api.get(d(ref, "/compare"), params={"from_version": "3", "to_version": "99"}).status_code == 422
    an = api.get(d(ref, "/analytics")).json()
    assert an["files"]["count"] == 5 and an["partitions"]["count"] == 3 and len(an["growth"]) == 7
    st = api.get(d(ref, "/storage")).json()
    assert st["listed"] and st["missing_total"] == 0 and st["live_files"] == 5
    assert api.get(d(ref, "/storage"), params={"max_objects": 10}).status_code == 422


def test_planner_routes(api, delta):
    _, ref = delta
    scan = api.post(d(ref, "/planners/scan"), json={"predicates": [{"column": "region", "op": "eq", "value": "EU"}]}, headers=H).json()
    assert scan["skipped_by_partition"]["files"] == 2 and scan["remaining"]["files"] == 3
    assert api.post(d(ref, "/planners/scan"), json={"predicates": [{"column": "nope", "op": "eq", "value": "1"}]}, headers=H).status_code == 422
    comp = api.post(d(ref, "/planners/compaction"), json={"target_bytes": 10**9, "min_file_bytes": 10**9}, headers=H).json()
    assert comp["files_before"] == 5 and comp["rewritten_files_with_deletion_vectors"] == 1
    assert api.post(d(ref, "/planners/compaction"), json={"min_input_files": 1}, headers=H).status_code == 422
    vac = api.post(d(ref, "/planners/vacuum"), json={"retention_hours": 0}, headers=H).json()
    assert vac["mode"] == "listing" and vac["warnings"] and vac["deletable_files"] >= 1
    assert api.post(d(ref, "/planners/vacuum"), json={"retention_hours": 1, "use_listing": False}, headers=H).json()["mode"] == "log_only"
    assert api.post(d(ref, "/planners/vacuum"), json={"retention_hours": -5}, headers=H).status_code == 422
    imp = api.post(d(ref, "/planners/delete-impact"), json={"predicates": [{"column": "region", "op": "eq", "value": "EU"}]}, headers=H).json()
    assert imp["mode"] == "deletion_vectors" and imp["files_dropped"]["files"] == 3 and imp["bytes_to_rewrite"] == 0


def test_sql_route(api, delta):
    _, ref = delta
    spark = api.get(d(ref, "/sql"), params={"engine": "spark", "version": "4"}).json()
    assert any(t["sql"].endswith("VERSION AS OF 4") for t in spark["templates"])
    assert api.get(d(ref, "/sql"), params={"engine": "trino"}).status_code == 200
    td = api.get(d(ref, "/sql"), params={"engine": "teradata"})
    assert td.status_code == 200 and td.json()["engine"] == "teradata"
    assert any(t["id"] == "delete" and t["destructive"] for t in td.json()["templates"])
    assert "unverified" in td.json()["disclaimer"]
    named = api.get(d(ref, "/sql"), params={"engine": "teradata", "datalake": 'my"lake'})
    assert named.status_code == 200
    assert all('"my""lake".' in t["sql"] for t in named.json()["templates"])
    historical = api.get(d(ref, "/sql"), params={"engine": "teradata", "version": 4, "datalake": "my_lake"})
    assert next(t["sql"] for t in historical.json()["templates"] if t["id"] == "version").endswith("FOR SNAPSHOT AS OF '4';")
    assert api.get(d(ref, "/sql"), params={"engine": "teradata", "datalake": " "}).status_code == 422
    assert api.get(d(ref, "/sql"), params={"engine": "spark", "datalake": "lake"}).status_code == 422


# ------------------------------------------------------------------ diagnostics through the shared job pipeline
def test_diagnostics_run_as_a_job_and_are_persisted_with_history(api, delta):
    _, ref = delta
    job = api.post(f"/api/v1/tables/{ref}/diagnostics", json={"snapshot_id": None}, headers=H).json()
    done = wait(api, job["job_id"])
    assert done["status"] == "completed", done
    rep = done["result"]
    assert rep["health"]["overall"] == 100 and rep["snapshot_id"] == "6" and len(rep["ran"]) == 15 and rep["run_id"]
    latest = api.get(f"/api/v1/tables/{ref}/diagnostics/latest").json()
    assert latest["run_id"] == rep["run_id"] and latest["stale"] is False and {f["finding_id"][:6] for f in latest["findings"]} == {"DELTA-"}
    hist = api.get(f"/api/v1/tables/{ref}/diagnostics/history").json()["items"]
    assert hist and hist[0]["failed"] == 0 and hist[0]["snapshot_id"] == "6"
    sync = api.post(f"/api/v1/tables/{ref}/diagnostics", json={"background": False, "include_storage": False}, headers=H).json()
    assert sync["storage_comparison"] is None and sync["health"]["overall"] == 100


def test_diagnostics_report_real_problems_and_go_stale_after_a_commit(api, delta):
    fx, ref = delta
    victim = next(p for p in fx.path.glob("region=AP/*.parquet"))
    victim.unlink()
    rep = api.post(f"/api/v1/tables/{ref}/diagnostics", json={"background": False}, headers=H).json()
    missing = next(f for f in rep["findings"] if f["finding_id"] == "DELTA-002.data")
    assert missing["status"] == "fail" and missing["severity"] == "critical" and rep["health"]["overall"] < 100
    write_deltalake(str(fx.path), rows(7000, 2, "US"), mode="append")
    api.post(f"/api/v1/tables/{ref}/refresh", headers=H)
    assert api.get(f"/api/v1/tables/{ref}/diagnostics/latest").json()["stale"] is True


# ------------------------------------------------------------------ guards
@pytest.mark.parametrize(("method", "suffix", "kwargs"), [
    ("get", "/tree", {"params": {"node": "root"}}), ("get", "/files", {}), ("get", "/schemas", {}), ("get", "/snapshots/6", {}), ("get", "/storage/summary", {}),
    ("get", "/analytics/growth", {}), ("get", "/export/snapshots.csv", {}), ("get", "/sql", {"params": {"engine": "spark"}}),
    ("post", "/planners/scan", {"json": {"predicates": []}}), ("post", "/planners/retention", {"json": {}}), ("post", "/planners/compaction", {"json": {}}),
    ("post", "/reports", {"json": {"format": "html"}}), ("post", "/index", {}),
])
def test_iceberg_only_routes_reject_delta_tables_clearly(api, delta, method, suffix, kwargs):
    _, ref = delta
    r = getattr(api, method)(f"/api/v1/tables/{ref}{suffix}", headers=H, **kwargs)
    assert r.status_code == 422 and r.json()["error"]["code"] == "unsupported_feature", (suffix, r.status_code, r.text)
    assert "delta tables" in r.json()["error"]["message"] and "Delta Explorer" in r.json()["error"]["hint"]


def test_assistant_and_golden_are_not_offered_for_delta_tables(api, delta):
    _, ref = delta
    assert api.post(f"/api/v1/tables/{ref}/assistant", json={"message": "hello"}, headers=H).status_code == 422
    assert api.get(f"/api/v1/tables/{ref}/assistant/status").status_code == 200  # the status probe is harmless; answering needs Iceberg metadata
    assert api.post(f"/api/v1/tables/{ref}/golden", headers=H).status_code == 422


def test_background_jobs_for_other_features_fail_cleanly_for_delta(api, delta):
    _, ref = delta
    for kind, payload in (("report", {"format": "html"}), ("export_zip", {"include_diagnostics": False}), ("storage_scan", {})):
        from otflens.services import jobs

        job_id = jobs.submit(kind, {"table_ref": ref, **payload}, "admin")
        job = wait(api, job_id)
        assert job["status"] == "failed" and "not available for delta tables" in (job["error"] or ""), (kind, job)


def test_delta_routes_reject_iceberg_tables(api, wh):
    t = build_v2_table(wh, name="ice")
    ref = open_table(api, t.location)
    r = api.get(d(ref, "/summary"))
    assert r.status_code == 422 and r.json()["error"]["code"] == "unsupported_feature" and "iceberg" in r.json()["error"]["message"]
    assert api.get(f"/api/v1/tables/{ref}/snapshots").json()["items"][0]["version_id"]
    assert api.get(f"/api/v1/tables/{ref}").json()["table"]["format"] == "iceberg"
    assert api.get(f"/api/v1/tables/{ref}/freshness").json()["stale"] is False


def test_unauthenticated_and_underprivileged_access(api, delta):
    _, ref = delta
    from fastapi.testclient import TestClient as TC

    from otflens.api.app import create_app

    with TC(create_app()) as anon:
        assert anon.get(d(ref, "/summary")).status_code == 401
    api.post("/api/v1/admin/users", json={"username": "vera", "password": "viewer-pass-1", "role": "viewer"})
    token = api.post("/api/v1/auth/login", json={"username": "vera", "password": "viewer-pass-1"}).json()["access_token"]
    vh = {"Authorization": "Bearer " + token}
    assert api.get(d(ref, "/summary"), headers=vh).status_code == 200 and api.get(d(ref, "/files"), headers=vh).status_code == 200
    assert api.post(d(ref, "/planners/scan"), json={"predicates": []}, headers={**H, **vh}).status_code == 403
    assert api.post(d(ref, "/planners/vacuum"), json={}, headers={**H, **vh}).status_code == 403
    assert api.get(d(ref, "/storage"), headers=vh).status_code == 403
    assert api.post(f"/api/v1/tables/{ref}/diagnostics", json={}, headers={**H, **vh}).status_code == 403


def test_recents_and_investigations_work_for_delta_tables(api, delta):
    _, ref = delta
    assert any(r["table_ref"] == ref for r in api.get("/api/v1/recents").json()["items"])
    inv = api.post("/api/v1/investigations", json={"name": "delta look", "table_ref": ref, "snapshot_id": "4", "notes": "n"}, headers=H)
    assert inv.status_code in (200, 201), inv.text
    assert inv.json()["table_ref"] == ref


def test_search_includes_delta_tables_from_a_catalog(api, wh, monkeypatch):
    fx = build_delta_table(wh, "searchable", dv=True, checkpoint=False)
    from otflens.api.routes import connections as routes
    from otflens.domain.models import TableFormat
    from otflens.plugins.base import CatalogPlugin, TableEntry

    class FakeCatalog(CatalogPlugin):
        type = "fake"
        display_name = "fake"

        def list_namespaces(self, parent=None):
            return [] if parent else [["sales"]]

        def list_tables(self, namespace):
            return [TableEntry(namespace=["sales"], name="events", format_hint=TableFormat.DELTA, table_location=fx.uri)]

        def resolve_table(self, ident):
            return TableEntry(namespace=["sales"], name="events", format_hint=TableFormat.DELTA, table_location=fx.uri)

        def test(self):
            return {}

    from otflens.services import table_service

    monkeypatch.setattr(routes, "build_catalog", lambda p, resolve, storage=None: FakeCatalog())
    monkeypatch.setattr(table_service, "get_table", lambda cid, p, resolve, ident, **kw: table_service.CachedTable(*table_service.open_handle(
        p, resolve, fx.uri, storage=storage_for(wh, local_to_uri(str(wh)))), profile=p))
    from otflens.db.models import Connection
    from otflens.db.session import session_scope

    with session_scope() as db:
        row = db.get(Connection, api.conn_id)
        row.catalog_type = "filesystem"
        row.catalog_config = {"warehouse": local_to_uri(str(wh))}
    found = api.get("/api/v1/search/tables", params={"format": "delta", "column": "region", "partition_field": "reg", "property": "delta.enableDeletionVectors"}).json()
    assert found["errors"] == [] and [i["ident"] for i in found["items"]] == ["sales.events"]
    assert found["items"][0]["format"] == "delta" and found["items"][0]["location"] == fx.uri and found["metadata_tables_loaded"] == 1
    by_name = api.get("/api/v1/search/tables", params={"q": "events"}).json()
    assert by_name["items"] and by_name["items"][0]["ident"] == "sales.events"
    none = api.get("/api/v1/search/tables", params={"format": "iceberg"}).json()
    assert none["items"] == []
    cols = api.get("/api/v1/search/tables", params={"column": "does-not-exist"}).json()
    assert cols["items"] == []
    listing = api.get(f"/api/v1/connections/{api.conn_id}/tables", params={"namespace": "sales"}).json()["items"]
    assert listing[0]["format"] == "delta" and json.dumps(listing)
    _ = time


# ----------------------------------------------------------------------------- data rows


def test_data_rows_apply_deletion_vector_paging_and_filters(api, wh):
    table = wh / "rows-dv"
    write_deltalake(str(table), pa.table({"id": range(100), "name": [f"n{i}" for i in range(100)]}))
    path = next(iter(current_adds(table)))
    pq.write_table(pa.table({"id": range(100), "name": [f"n{i}" for i in range(100)]}), table / path, row_group_size=10)
    add_deletion_vector(table, path, [0, 1, 2, 15, 99])
    ref = open_table(api, local_to_uri(str(table)))
    first = api.get(d(ref, "/files/rows"), params={"path": path, "limit": 5})
    assert first.status_code == 200, first.text
    r = first.json()
    assert [c["name"] for c in r["columns"]] == ["id", "name"] and all(c["source"] == "file" for c in r["columns"])
    assert [row["id"] for row in r["rows"]] == [3, 4, 5, 6, 7] and r["row_positions"] == [3, 4, 5, 6, 7]
    assert r["total_rows"] == 95 and r["rows_in_file"] == 100 and r["deleted_rows"] == 5
    page = api.get(d(ref, "/files/rows"), params={"path": path, "offset": 10, "limit": 4}).json()
    assert [row["id"] for row in page["rows"]] == [13, 14, 16, 17]  # 15 is deleted
    with_deleted = api.get(d(ref, "/files/rows"), params={"path": path, "limit": 4, "include_deleted": "true"}).json()
    assert [row["id"] for row in with_deleted["rows"]] == [0, 1, 2, 3] and with_deleted["deleted"] == [True, True, True, False]
    assert with_deleted["total_rows"] == 100
    flt = api.get(d(ref, "/files/rows"), params={"path": path, "filters": json.dumps({"name": "n42"}), "columns": ["name"]}).json()
    assert flt["rows"] == [{"name": "n42"}] and flt["row_positions"] == [42] and flt["total_rows"] is None
    assert api.get(d(ref, "/files/rows"), params={"path": path, "filters": json.dumps({"id": 15})}).json()["rows"] == []
    assert api.get(d(ref, "/files/rows"), params={"path": path, "columns": ["nope"]}).status_code == 422
    assert api.get(d(ref, "/files/rows"), params={"path": path, "filters": "[1]"}).status_code == 422
    assert api.get(d(ref, "/files/rows"), params={"path": "ghost.parquet"}).status_code == 404
    with TestClient(api.app) as anonymous:
        assert anonymous.get(d(ref, "/files/rows"), params={"path": path}).status_code == 401


def test_data_rows_use_logical_names_and_partition_values(api, wh):
    table = wh / "rows-mapped"
    write_deltalake(str(table), pa.table({"logical_id": [7, 8], "region": ["EU", "EU"]}), partition_by=["region"])
    path = next(iter(current_adds(table)))
    pq.write_table(pa.table({"physical-id": [7, 8]}), table / path)
    log = table / "_delta_log" / f"{0:020d}.json"
    actions = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    metadata = next(action["metaData"] for action in actions if "metaData" in action)
    schema = json.loads(metadata["schemaString"])
    schema["fields"][0]["metadata"]["delta.columnMapping.physicalName"] = "physical-id"
    metadata["schemaString"] = json.dumps(schema)
    log.write_text("\n".join(json.dumps(action) for action in actions), encoding="utf-8")
    ref = open_table(api, local_to_uri(str(table)))
    r = api.get(d(ref, "/files/rows"), params={"path": path}).json()
    assert {c["name"]: c["source"] for c in r["columns"]} == {"logical_id": "file", "region": "partition"}
    assert r["rows"] == [{"logical_id": 7, "region": "EU"}, {"logical_id": 8, "region": "EU"}]
    assert api.get(d(ref, "/files/rows"), params={"path": path, "filters": json.dumps({"region": "US"})}).json()["rows"] == []
    assert len(api.get(d(ref, "/files/rows"), params={"path": path, "filters": json.dumps({"region": "EU"})}).json()["rows"]) == 2
