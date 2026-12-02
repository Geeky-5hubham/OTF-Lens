from __future__ import annotations

from datetime import date

from conftest import SCHEMA, build_v2_table, load_handle, make_rows

from otflens.demo.fixtures import DataFileSpec
from otflens.domain.models import FindingStatus
from otflens.services.diagnostics import compute_health, run_diagnostics
from otflens.services.diff import compare_tables, diff_metadata_files, snapshot_diff


def _by_id(report):
    out = {}
    for f in report.findings:
        out.setdefault(f.finding_id, []).append(f)
    return out


def test_diagnostics_on_healthy_small_table(wh):
    t = build_v2_table(wh, name="healthy")
    h, storage = load_handle(wh, t)
    rep = run_diagnostics(h, storage, thresholds={"small_file_bytes": 10})
    ids = _by_id(rep)
    assert ids["STRUCT-001"][0].status == FindingStatus.PASS
    assert ids["STRUCT-003"][0].status == FindingStatus.PASS
    assert ids["STRUCT-004"][0].status == FindingStatus.PASS
    assert ids["SPEC-001"][0].status == FindingStatus.PASS
    assert ids["SPEC-002"][0].status == FindingStatus.PASS
    assert rep.health["overall"] is not None and rep.health["overall"] >= 80
    assert ids["DELETE-003"][0].status == FindingStatus.NOT_APPLICABLE  # v2: no deletion vectors
    # unsupported checks never reduce the score
    assert all(f.status != FindingStatus.FAIL or f.finding_id != "DELETE-003" for f in rep.findings)


def test_missing_and_orphan_findings(wh):
    t = build_v2_table(wh, name="sick")
    t.add_orphan("data/leftover.parquet", b"x" * 2048)
    t.remove_physical(t.live_data_files()[0]["file_path"])
    h, storage = load_handle(wh, t)
    from otflens.services import storage_tree

    storage_tree.ensure_paths(h, storage, orphan_grace_ms=0)
    rep = run_diagnostics(h, storage, thresholds={"orphan_grace_hours": 0})
    ids = {}
    for f in rep.findings:
        ids.setdefault(f.finding_id.split(".")[0], []).append(f)
    live = [f for f in ids["STRUCT-004"] if f.finding_id == "STRUCT-004.live"]
    assert live and live[0].status == FindingStatus.FAIL and live[0].severity.value == "critical"
    assert any(f.status == FindingStatus.FAIL for f in ids.get("LAYOUT-006", []))
    assert rep.health["dimensions"]["metadata"]["score"] <= 60


def test_unreadable_manifest_reported(wh):
    t = build_v2_table(wh, name="nomanifest")
    t.remove_physical(t.manifests[0].path)
    h, storage = load_handle(wh, t)
    rep = run_diagnostics(h, storage, only=["STRUCT-003"])
    f = rep.findings[0]
    assert f.status == FindingStatus.FAIL and "manifest" in f.description


def test_small_files_and_missing_stats(wh):
    t = build_v2_table(wh, name="smallfiles")
    for i in range(12):
        t.commit("append", add=[DataFileSpec(make_rows(10_000 + i * 10, 5, "EU", date(2026, 11, 5)), {"region": "EU"}, omit_stats=True)], app_id="flink",
                 ts_ms=t.ts + 60_000)
    h, storage = load_handle(wh, t)
    rep = run_diagnostics(h, storage, thresholds={"small_file_bytes": 1024 * 1024})
    ids = _by_id(rep)
    assert ids["LAYOUT-001"][0].status == FindingStatus.FAIL
    assert ids["LAYOUT-001"][0].measured["small_files"] == 15
    assert ids["STATS-003"][0].status == FindingStatus.FAIL and ids["STATS-003"][0].measured["files_without_metrics"] == 12
    assert ids["STATS-001"][0].status == FindingStatus.FAIL
    assert ids["SNAP-004"][0].status == FindingStatus.FAIL  # burst of tiny commits (12 > threshold 10)
    assert ids["SNAP-004"][0].measured["writers"]["flink"] == 12


def test_spec_violations_detected(wh):
    t = build_v2_table(wh, name="badspec")
    t.last_column_id = 2  # lower than max field id (5)
    t._write_metadata(t.ts)
    h, storage = load_handle(wh, t)
    rep = run_diagnostics(h, storage, only=["SPEC-001"])
    f = rep.findings[0]
    assert f.status == FindingStatus.FAIL and any("last-column-id" in e for e in f.evidence)


def test_health_scoring_is_transparent_and_configurable(wh):
    t = build_v2_table(wh, name="score")
    h, storage = load_handle(wh, t)
    rep = run_diagnostics(h, storage)
    assert "methodology" in rep.health and rep.health["methodology"]["penalties"]["critical"] == 40
    custom = compute_health(rep.findings, {f.finding_id.split(".")[0]: "metadata" for f in rep.findings}, {"penalties": {"low": 50}})
    assert custom["methodology"]["penalties"]["low"] == 50


def test_deletes_and_dv_diagnostics(wh):
    t = build_v2_table(wh, name="dv3", version=3)
    target = t.live_data_files()[0]["file_path"]
    t.commit("delete", add_deletes=t.write_deletion_vectors({target: list(range(0, 50))}, partition={"region": "EU"}))
    h, storage = load_handle(wh, t)
    rep = run_diagnostics(h, storage)
    ids = _by_id(rep)
    assert ids["DELETE-003"][0].status == FindingStatus.PASS
    assert ids["DELETE-001"][0].status == FindingStatus.FAIL  # 50 deleted rows out of 250 => 20 % ratio
    assert ids["DELETE-001"][0].measured["delete_records"] == 50


def test_snapshot_diff(wh):
    t = build_v2_table(wh, name="diff")
    victim = t.live_data_files()[0]["file_path"]
    t.commit("overwrite", remove=[victim], add=[DataFileSpec(make_rows(700, 20, "EU", date(2026, 11, 7)), {"region": "EU"})])
    h, _ = load_handle(wh, t)
    snaps = h.list_versions()
    d = snapshot_diff(h, snaps[0].version_id, snaps[-1].version_id)
    assert d.totals["added_data_files"] == 2 and d.totals["removed_data_files"] == 1
    assert d.record_delta == d.totals["records_to"] - d.totals["records_from"]
    assert d.summary_changes["total-records"]["from"] == "200"
    assert any(r.path == victim for r in d.removed_files)
    assert d.replaced_files and d.replaced_files[0]["partition"] == "region=EU"


def test_metadata_json_diff_and_schema_changes(wh):
    t = build_v2_table(wh, name="mdiff")
    first_meta = t.last_metadata_path
    fields = [dict(f) for f in SCHEMA] + [{"id": 6, "name": "channel", "required": False, "type": "string"}]
    t.set_schema(fields)
    t.properties["write.format.default"] = "parquet"
    t.commit("append", add=[DataFileSpec(make_rows(900, 3, "EU", date(2026, 11, 8)), {"region": "EU"})])
    h, storage = load_handle(wh, t)
    d = diff_metadata_files(storage, first_meta, t.last_metadata_path)
    assert d["schema_changes"][0]["change"] == "added" and d["schema_changes"][0]["new_name"] == "channel"
    assert d["property_changes"]["write.format.default"] == {"from": None, "to": "parquet"}
    assert len(d["snapshots_added"]) == 1
    assert any(c["path"].startswith("schemas") for c in d["changes"])


def test_compare_tables(wh):
    a = build_v2_table(wh, name="cmp_a")
    b = build_v2_table(wh, name="cmp_b", version=3)
    ha, _ = load_handle(wh, a)
    hb, _ = load_handle(wh, b)
    res = compare_tables({"A": ha, "B": hb})
    assert res["tables"]["A"]["total_records"] == res["tables"]["B"]["total_records"] == 250
    assert res["tables"]["B"]["format_version"] == 3
    assert any(r["column"] == "amount" and r["identical"] for r in res["schema"])
    assert res["tables"]["A"]["column_bounds"]["id"]["min"] == 1
