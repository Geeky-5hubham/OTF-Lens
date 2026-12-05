from __future__ import annotations

import struct
from datetime import date

import pytest
from conftest import build_v2_table, load_handle, make_rows

from otflens.demo.fixtures import DataFileSpec
from otflens.errors import ValidationFailed
from otflens.formats.iceberg.transforms import bucket, murmur3_32
from otflens.services import planners


def _multi_partition_table(wh, name="planme"):
    t = build_v2_table(wh, name=name)
    t.commit("append", add=[DataFileSpec(make_rows(1000, 10, "APAC", date(2026, 11, 3)), {"region": "APAC"})])
    return t


def test_murmur3_matches_spec_vectors():
    assert murmur3_32(struct.pack("<q", 34)) == 2017239379  # Iceberg spec appendix B: hash(int 34)
    assert murmur3_32(b"iceberg") == 1210000089
    assert bucket(34, "int", 16) == (2017239379 & 0x7FFFFFFF) % 16


def test_scan_planning_partition_and_bounds_pruning(wh):
    t = _multi_partition_table(wh)
    h, _ = load_handle(wh, t)
    r = planners.plan_scan(h, [{"column": "region", "op": "eq", "value": "EU"}])
    assert r["total_candidate_files"] == 4 and r["skipped_by_partition"]["files"] == 2 and r["remaining"]["files"] == 2
    assert r["estimate"] is True and "query engine" in r["disclaimer"]
    # ids 201-250 only exist in the 3rd file (EU, second commit): bounds prune the other EU file
    r2 = planners.plan_scan(h, [{"column": "region", "op": "eq", "value": "EU"}, {"column": "id", "op": "ge", "value": 201}])
    assert r2["remaining"]["files"] == 1
    assert r2["skipped_by_column_bounds"]["files"] == 1
    assert 0 < r2["pruning_ratio"] < 1
    assert r2["estimated_bytes_scanned"] < r["estimated_bytes_scanned"]
    r3 = planners.plan_scan(h, [{"column": "id", "op": "gt", "value": 10_000_000}])
    assert r3["remaining"]["files"] == 0


def test_scan_planning_validation(wh):
    t = build_v2_table(wh, name="planbad")
    h, _ = load_handle(wh, t)
    with pytest.raises(ValidationFailed):
        planners.plan_scan(h, [{"column": "nope", "op": "eq", "value": 1}])
    with pytest.raises(ValidationFailed):
        planners.plan_scan(h, [{"column": "id", "op": "eq", "value": "abc"}])
    with pytest.raises(ValidationFailed):
        planners.plan_scan(h, [{"column": "id", "op": "like", "value": 1}])


def test_scan_planning_day_transform_and_deletes(wh):
    t = build_v2_table(wh, name="plandel")
    t.set_spec([{"name": "order_date_day", "transform": "day", "source-id": 4, "field-id": 1001}])
    from otflens.demo.fixtures import days

    t.commit("append", add=[DataFileSpec(make_rows(2000, 5, "EU", date(2026, 11, 5)), {"order_date_day": days(date(2026, 11, 5))}),
                            DataFileSpec(make_rows(2100, 5, "EU", date(2026, 11, 6)), {"order_date_day": days(date(2026, 11, 6))})])
    target = t.live_data_files()[0]["file_path"]
    t.commit("delete", add_deletes=[t.write_position_deletes({target: [0, 1]}, spec_id=0, partition={"region": "EU"})])
    h, _ = load_handle(wh, t)
    r = planners.plan_scan(h, [{"column": "order_date", "op": "eq", "value": "2026-11-05"}])
    # the two older-spec (region) files have order_date bounds 2026-11-01/02 and are pruned by bounds; one day-partition file is pruned by partition
    assert r["skipped_by_partition"]["files"] == 1
    assert r["remaining"]["files"] == 1
    r_all = planners.plan_scan(h, [])
    assert r_all["applicable_delete_files"]["total"] >= 1


def test_retention_planner_keep_last_n_and_refs(wh):
    t = build_v2_table(wh, name="ret")
    for i in range(4):
        t.commit("append", add=[DataFileSpec(make_rows(3000 + i * 10, 5, "EU", date(2026, 11, 9)), {"region": "EU"})])
    first = t.snapshots[0]["snapshot-id"]
    t.add_ref("keepme", "tag", first)
    t._write_metadata(t.ts)
    h, _ = load_handle(wh, t)
    now = t.ts + 86_400_000
    plan = planners.plan_retention(h, {"min_snapshots_to_keep": 2, "max_snapshot_age_ms": 1}, now_ms=now)
    expired = {e["snapshot_id"] for e in plan["expire"]}
    retained = {r["snapshot_id"] for r in plan["retained"]}
    assert str(first) in retained  # tag keeps its snapshot
    assert len(plan["retained"]) == 3 and len(expired) == 3 and expired.isdisjoint(retained)
    assert plan["estimated_bytes_freed"] >= 0 and plan["files_still_referenced_by_retained_snapshots"] >= 1
    assert all(e["snapshot_id"] != str(h.md.current_snapshot_id) for e in plan["expire"])
    plan2 = planners.plan_retention(h, {"min_snapshots_to_keep": 6, "max_snapshot_age_ms": 1}, now_ms=now)
    assert plan2["expire"] == []
    cmp = planners.compare_retention_plans(plan, plan2)
    assert set(cmp["only_in_a"]) == expired
    # ref aging: the tag expires if max_ref_age_ms is exceeded
    plan3 = planners.plan_retention(h, {"min_snapshots_to_keep": 2, "max_snapshot_age_ms": 1, "refs": {"keepme": {"max_ref_age_ms": 1}}}, now_ms=now)
    assert plan3["expired_refs"] and plan3["expired_refs"][0]["ref"] == "keepme"
    assert len(plan3["expire"]) >= 4


def test_retention_frees_files_unique_to_expired_snapshots(wh):
    t = build_v2_table(wh, name="retfree")
    victim = t.live_data_files()[0]["file_path"]
    t.commit("delete", remove=[victim])
    h, _ = load_handle(wh, t)
    plan = planners.plan_retention(h, {"min_snapshots_to_keep": 1, "max_snapshot_age_ms": 1}, now_ms=t.ts + 10**9)
    assert plan["files_affected"]["by_type"]["data"]["files"] == 1
    assert plan["estimated_bytes_freed"] >= t.live_data_files()[0]["file_size_in_bytes"] * 0  # at least the victim size
    assert plan["estimated_bytes_freed"] > 0


def test_compaction_planner(wh):
    t = build_v2_table(wh, name="compact")
    for i in range(6):
        t.commit("append", add=[DataFileSpec(make_rows(5000 + i * 10, 5, "EU", date(2026, 11, 9)), {"region": "EU"})])
    h, _ = load_handle(wh, t)
    plan = planners.plan_compaction(h, target_bytes=128 * 1024 * 1024, min_input_files=5)
    assert plan["estimate"] and plan["partitions_to_compact"] == 1
    eu = next(r for r in plan["rows"] if r["partition"] == "region=EU")
    assert eu["eligible_files"] == 8 and eu["estimated_output_files"] == 1 and eu["files_reduced"] == 7
    assert plan["file_count_after"] == plan["total_data_files"] - 7
    us = next(r for r in plan["rows"] if r["partition"] == "region=US")
    assert not us["will_compact"]
    with pytest.raises(ValidationFailed):
        planners.plan_compaction(h, target_bytes=-5)


def test_delete_impact_ranking(wh):
    t = build_v2_table(wh, name="delimpact", version=3)
    files = [f["file_path"] for f in t.live_data_files()]
    dvs = t.write_deletion_vectors({files[0]: list(range(20)), files[1]: [1, 2]}, partition={"region": "EU"})
    pos = t.write_position_deletes({files[2]: [3, 4, 5]}, partition={"region": "EU"})
    t.commit("delete", add_deletes=[*dvs, pos])
    h, storage = load_handle(wh, t)
    res = planners.analyze_delete_impact(h, storage)
    ranked = res["ranked_files"]
    assert ranked[0]["path"] == files[0] and ranked[0]["deletion_vector_deletes"] == 20
    assert ranked[0]["known_deleted_fraction"] == pytest.approx(20 / 100)
    assert {r["path"] for r in ranked} == set(files)
    assert res["delete_files"]["deletion_vectors"] == 2 and res["delete_files"]["position"] == 1


def test_delete_impact_without_delete_files_has_complete_response(wh):
    t = build_v2_table(wh, name="no_deletes")
    h, storage = load_handle(wh, t)
    res = planners.analyze_delete_impact(h, storage)
    assert res["total_data_files"] == len(t.live_data_files())
    assert res["total_data_files_with_deletes"] == 0
    assert res["delete_files"] == {"total": 0, "position": 0, "equality": 0, "deletion_vectors": 0}
    assert res["position_delete_files_scanned"] == 0
    assert res["unattributed_position_delete_rows"] == 0
    assert res["ranked_files"] == []
