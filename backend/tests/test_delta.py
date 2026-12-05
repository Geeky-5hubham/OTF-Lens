"""Delta Lake: log reader, deletion vectors, services, planners, diagnostics and SQL templates.

Real tables come from delta-rs; edge cases that no real writer produces here (column mapping, truncated statistics, corrupt vectors)
use hand-built logs.
"""

from __future__ import annotations

import json
import os
import time
import uuid
import warnings
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from conftest import storage_for
from delta_fixtures import add_deletion_vector, build_delta_table, current_adds, rows
from deltalake import DeltaTable, write_deltalake

from otflens.errors import (
    MalformedFile,
    MetadataError,
    NotFound,
    PathNotAuthorized,
    UnsupportedFeature,
    ValidationFailed,
)
from otflens.formats import delta as delta_format
from otflens.formats.delta import DeltaPlugin, diff_schemas
from otflens.readers import delta_dv
from otflens.services import delta as ds
from otflens.services import delta_planners as pl
from otflens.services import delta_sql
from otflens.services.delta_diagnostics import run_delta_diagnostics
from otflens.storage.paths import local_to_uri

warnings.simplefilter("ignore", DeprecationWarning)
DAY = 86_400_000


# ------------------------------------------------------------------ helpers
def _write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def commit(root: Path, version: int, actions: list[dict]) -> None:
    _write(root, f"_delta_log/{version:020d}.json", "\n".join(json.dumps(a) for a in actions))


SCHEMA = {"type": "struct", "fields": [
    {"name": "id", "type": "long", "nullable": False, "metadata": {}},
    {"name": "region", "type": "string", "nullable": True, "metadata": {}},
    {"name": "day", "type": "date", "nullable": True, "metadata": {}},
    {"name": "ts", "type": "timestamp", "nullable": True, "metadata": {}},
    {"name": "amount", "type": "decimal(10,2)", "nullable": True, "metadata": {}},
    {"name": "name", "type": "string", "nullable": True, "metadata": {}},
]}
PROTOCOL = {"protocol": {"minReaderVersion": 1, "minWriterVersion": 2}}


def meta(partition: list[str] | None = None, schema: dict | None = None, **config: str) -> dict:
    return {"metaData": {"id": "tbl", "schemaString": json.dumps(schema or SCHEMA), "partitionColumns": partition if partition is not None else ["region"],
                         "configuration": config}}


def afile(path: str, *, size: int = 1000, region: str | None = "EU", records: int = 100, minv: dict | None = None, maxv: dict | None = None,
          nulls: dict | None = None, stats: bool = True, dv: dict | None = None, mtime: int = 1000) -> dict:
    body: dict = {"path": path, "size": size, "partitionValues": {"region": region}, "modificationTime": mtime, "dataChange": True}
    if stats:
        body["stats"] = json.dumps({"numRecords": records, "minValues": minv or {}, "maxValues": maxv or {}, "nullCount": nulls or {}})
    if dv:
        body["deletionVector"] = dv
    return {"add": body}


def rm(path: str, ts: int, size: int = 1000, region: str | None = "EU") -> dict:
    return {"remove": {"path": path, "deletionTimestamp": ts, "dataChange": True, "size": size, "partitionValues": {"region": region}}}


def info(ts: int, op: str = "WRITE") -> dict:
    return {"commitInfo": {"timestamp": ts, "operation": op}}


def load(wh: Path, name: str, versions: dict[int, list[dict]]):
    root = wh / name
    for v, actions in versions.items():
        commit(root, v, actions)
    uri = local_to_uri(str(root))
    return DeltaPlugin().load_table(storage_for(wh, uri), uri), root


def basic(wh: Path, name: str, files: list[dict], **config: str):
    return load(wh, name, {0: [PROTOCOL, meta(**config), info(1000), *files]})


@pytest.fixture
def real(wh):
    fx = build_delta_table(wh)
    st = storage_for(wh, fx.uri)
    return fx, st, DeltaPlugin().load_table(st, fx.uri)


def table_rows(path: Path, version: int | None = None) -> int:
    return DeltaTable(str(path), version=version).to_pyarrow_table(engine="datafusion").num_rows


def reference_files(path: Path, version: int | None = None) -> set[str]:
    """Active file paths according to delta-rs, relative to the table root."""
    marker = path.name + "/"
    return {u.replace("\\", "/").split(marker, 1)[1] for u in DeltaTable(str(path), version=version).file_uris()}


# ================================================================== reader: real writer
def test_real_table_loads_with_complete_history(real):
    fx, _, h = real
    assert h.history_complete and h.checkpoint_version is None and h.checkpoint_versions == [4]
    assert [(v.version_id, v.operation) for v in h.versions] == [("0", "WRITE"), ("1", "WRITE"), ("2", "WRITE"), ("3", "WRITE"), ("4", "DELETE"), ("5", "DELETE"), ("6", "DELETE")]
    t = h.table()
    assert t.format.value == "delta" and t.name == "events" and t.current_version_id == "6" and t.table_uuid
    assert [f.name for f in t.schemas[0].fields] == ["id", "region", "amount", "status"]
    assert [f.name for f in t.partition_specs[0].fields] == ["region"] and t.capabilities.uses_deletion_vectors
    assert t.properties["delta.enableDeletionVectors"] == "true"
    assert h.versions[0].added_files == 2 and h.versions[1].parent_id == "0" and h.versions[0].parent_id is None


def test_every_version_matches_the_reference_reader(real):
    fx, _, h = real
    for v in range(0, 7):
        assert {f.path for f in h.files_at(v).values()} == reference_files(fx.path, v), f"version {v}"


def test_total_rows_match_the_reference_reader_including_deletion_vectors(real):
    fx, _, h = real
    assert h.versions[-1].total_records == table_rows(fx.path) == 105
    assert h.versions[-1].total_delete_files == 2 and h.totals.dv_rows == 5
    assert h.versions[-2].total_records == 107  # only the first vector applied


def test_state_at_is_cached_and_correct_for_old_versions(real):
    _, _, h = real
    old = h.files_at(0)
    assert len(old) == 2 and h.files_at(0) is old
    assert len(h.files_at(None)) == len(h.live)


def test_loading_starts_from_a_checkpoint_when_older_commits_are_gone(wh):
    fx = build_delta_table(wh, "cp")
    log = fx.path / "_delta_log"
    full = DeltaPlugin().load_table(storage_for(wh, fx.uri), fx.uri)
    for v in range(0, 4):
        (log / f"{v:020d}.json").unlink()
    h = DeltaPlugin().load_table(storage_for(wh, fx.uri), fx.uri)
    assert not h.history_complete and h.checkpoint_version == 4 and "checkpoint version 4" in h.history_note
    assert [v.version_id for v in h.versions] == ["4", "5", "6"]
    assert h.versions[0].operation == "DELETE" or h.versions[0].operation == "CHECKPOINT"
    assert h.versions[0].added_files is None and h.versions[0].timestamp_ms > 0  # taken from the commit file or checkpoint time
    assert {f.path for f in h.live.values()} == {f.path for f in full.live.values()}
    assert h.totals.records == full.totals.records and h.totals.dv_rows == full.totals.dv_rows
    with pytest.raises(MetadataError, match="not available"):
        h.files_at(2)


def test_long_histories_replay_from_the_latest_checkpoint(wh, monkeypatch):
    fx = build_delta_table(wh, "long")
    monkeypatch.setattr(delta_format, "MAX_FULL_HISTORY_COMMITS", 3)
    h = DeltaPlugin().load_table(storage_for(wh, fx.uri), fx.uri)
    assert h.checkpoint_version == 4 and "Long history" in h.history_note and [v.version_id for v in h.versions] == ["4", "5", "6"]


def test_schema_evolution_with_a_real_writer(wh):
    root = wh / "evolve"
    write_deltalake(str(root), rows(0, 10, "EU"), partition_by=["region"])
    extra = rows(10, 10, "EU").append_column("note", pa.array(["x"] * 10))
    write_deltalake(str(root), extra, mode="append", schema_mode="merge")
    uri = local_to_uri(str(root))
    h = DeltaPlugin().load_table(storage_for(wh, uri), uri)
    assert len(h.schemas) == 2 and h.schema_versions == [0, 1]
    changes = h.schema_history()
    assert [(c.change, c.new_name) for c in changes] == [("added", "note")] and changes[0].version_id == "1"
    assert h.versions[1].summary.get("schema_changed") == "true"
    assert [f.name for f in h.schema_at(0).fields] == ["id", "region", "amount", "status"] and h.table().capabilities.has_schema_evolution
    view = ds.schema_view(h)
    assert view["current_schema_id"] == 1 and view["note"] and len(view["history"]) == 1


def test_percent_encoded_and_absolute_paths(wh):
    root = wh / "paths"
    other = local_to_uri(str(wh / "elsewhere" / "x.parquet"))
    commit(root, 0, [PROTOCOL, meta(), info(1), afile("region=A%20B/part%201.parquet", region="A B"), afile(other)])
    uri = local_to_uri(str(root))
    h = DeltaPlugin().load_table(storage_for(wh, uri), uri)
    inside = h.live["region=A%20B/part%201.parquet"]
    assert inside.uri.endswith("/paths/region=A B/part 1.parquet") and not inside.external
    assert h.live[other].external
    assert ds.partition_key(h, inside) == "region=A B"


# ================================================================== reader: validation
@pytest.mark.parametrize(("files", "error", "message"), [
    ({2: [{}]}, MetadataError, "no complete checkpoint"),
    ({0: [{}], 2: [{}]}, MetadataError, "missing version 1"),
    ({0: "{broken"}, MetadataError, "Malformed Delta commit"),
    ({0: "[]"}, MetadataError, "non-object action"),
    ({0: [{}]}, MetadataError, "schema and protocol"),
    ({0: [{"add": {"path": ""}}]}, MetadataError, "Invalid add path"),
    ({0: [{"add": "oops"}]}, MetadataError, "Invalid add action"),
    ({0: [PROTOCOL, {"metaData": {"id": "x"}}]}, MetadataError, "no schemaString"),
    ({0: [PROTOCOL, {"metaData": {"schemaString": "not json"}}]}, MetadataError, "invalid schemaString"),
    ({0: [PROTOCOL, meta(), {"add": {"path": "a", "partitionValues": ["x"]}}]}, MetadataError, "partitionValues"),
])
def test_incomplete_or_malformed_logs_are_rejected(wh, files, error, message):
    root = wh / "bad"
    for v, content in files.items():
        if isinstance(content, str):
            _write(root, f"_delta_log/{v:020d}.json", content)
        else:
            commit(root, v, content)
    uri = local_to_uri(str(root))
    with pytest.raises(error, match=message):
        DeltaPlugin().load_table(storage_for(wh, uri), uri)


@pytest.mark.parametrize(("protocol", "message"), [
    ({"minReaderVersion": 4}, "reader version 4"),
    ({"minReaderVersion": 3, "readerFeatures": ["v2Checkpoint"]}, "v2Checkpoint"),
    ({"minReaderVersion": 3, "readerFeatures": ["catalogManaged"]}, "catalogManaged"),
    ({"minReaderVersion": 3, "readerFeatures": ["deletionVectors", "somethingNew"]}, "somethingNew"),
])
def test_unsupported_protocols_are_named(wh, protocol, message):
    root = wh / "proto"
    commit(root, 0, [{"protocol": protocol}, meta()])
    uri = local_to_uri(str(root))
    with pytest.raises(UnsupportedFeature, match=message):
        DeltaPlugin().load_table(storage_for(wh, uri), uri)


def test_supported_reader_features_and_invalid_protocol_versions(wh):
    h, _ = load(wh, "feat", {0: [{"protocol": {"minReaderVersion": 3, "minWriterVersion": 7, "readerFeatures": ["deletionVectors", "columnMapping", "timestampNtz"],
                                              "writerFeatures": ["deletionVectors", "appendOnly"]}}, meta()]})
    assert h.table().capabilities.uses_deletion_vectors and h.table().format_version == 3
    root = wh / "badproto"
    commit(root, 0, [{"protocol": {"minReaderVersion": "x"}}, meta()])
    uri = local_to_uri(str(root))
    with pytest.raises(MetadataError, match="minReaderVersion"):
        DeltaPlugin().load_table(storage_for(wh, uri), uri)


def test_only_real_log_files_count_and_detection_is_strict(wh):
    root = wh / "names"
    commit(root, 0, [PROTOCOL, meta()])
    _write(root, "_delta_log/00000000000000000001.extra.json", "not a commit")
    _write(root, "_delta_log/_last_checkpoint", "{}")
    uri = local_to_uri(str(root))
    st = storage_for(wh, uri)
    assert DeltaPlugin().detect(st, uri).format.value == "delta"
    assert [v.version_id for v in DeltaPlugin().load_table(st, uri).versions] == ["0"]
    stray = wh / "stray"
    _write(stray, "_delta_log/notes.txt", "x")
    stray_uri = local_to_uri(str(stray))
    assert DeltaPlugin().detect(storage_for(wh, stray_uri), stray_uri) is None
    assert DeltaPlugin().detect(storage_for(wh, local_to_uri(str(wh / "nothing"))), local_to_uri(str(wh / "nothing"))) is None


def _checkpoint_rows(adds: list[dict] | None = None, removes: list[dict] | None = None) -> list[dict]:
    out = [{"protocol": {"minReaderVersion": 1}, "metaData": None, "add": None, "remove": None},
           {"protocol": None, "metaData": {"schemaString": json.dumps(SCHEMA), "id": "t", "partitionColumns": ["region"]}, "add": None, "remove": None}]
    out += [{"protocol": None, "metaData": None, "add": a, "remove": None} for a in adds or []]
    out += [{"protocol": None, "metaData": None, "add": None, "remove": r} for r in removes or []]
    return out


@pytest.mark.parametrize("multipart", [False, True])
def test_synthetic_checkpoints_single_and_multipart(wh, multipart):
    root = wh / "cp_syn"
    log = root / "_delta_log"
    log.mkdir(parents=True)
    rows_ = _checkpoint_rows([{"path": "a.parquet", "size": 10, "partitionValues": {"region": "EU"}}], [{"path": "old.parquet", "deletionTimestamp": 5000, "size": 7}])
    if multipart:
        pq.write_table(pa.Table.from_pylist(rows_[:3]), log / f"{5:020d}.checkpoint.{1:010d}.{2:010d}.parquet")
        pq.write_table(pa.Table.from_pylist(rows_[3:]), log / f"{5:020d}.checkpoint.{2:010d}.{2:010d}.parquet")
    else:
        pq.write_table(pa.Table.from_pylist(rows_), log / f"{5:020d}.checkpoint.parquet")
    commit(root, 6, [info(6000), afile("b.parquet")])
    uri = local_to_uri(str(root))
    h = DeltaPlugin().load_table(storage_for(wh, uri), uri)
    assert h.checkpoint_version == 5 and [v.version_id for v in h.versions] == ["5", "6"]
    assert set(h.live) == {"a.parquet", "b.parquet"} and set(h.tombstones) == {"old.parquet"}
    assert h.tombstones["old.parquet"].deletion_timestamp == 5000
    assert h.versions[0].operation == "CHECKPOINT" and h.versions[0].summary["checkpoint"] == "true"
    assert set(h.files_at(5)) == {"a.parquet"} and set(h.files_at(6)) == {"a.parquet", "b.parquet"}


def test_incomplete_checkpoint_parts_are_not_used(wh):
    root = wh / "cp_part"
    log = root / "_delta_log"
    log.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(_checkpoint_rows()), log / f"{5:020d}.checkpoint.{1:010d}.{2:010d}.parquet")
    uri = local_to_uri(str(root))
    with pytest.raises(MetadataError, match="no complete checkpoint"):
        DeltaPlugin().load_table(storage_for(wh, uri), uri)


def test_checkpoint_with_a_gap_after_it_and_v2_checkpoints(wh):
    root = wh / "cp_gap"
    log = root / "_delta_log"
    log.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(_checkpoint_rows()), log / f"{5:020d}.checkpoint.parquet")
    commit(root, 7, [info(1)])
    uri = local_to_uri(str(root))
    with pytest.raises(MetadataError):
        DeltaPlugin().load_table(storage_for(wh, uri), uri)
    root2 = wh / "cp_v2"
    _write(root2, f"_delta_log/{5:020d}.checkpoint.abcd-uuid.parquet", "x")
    uri2 = local_to_uri(str(root2))
    with pytest.raises(UnsupportedFeature, match="v2 checkpoints"):
        DeltaPlugin().load_table(storage_for(wh, uri2), uri2)


def test_checkpoint_sidecar_rows_are_rejected(wh):
    root = wh / "cp_sidecar"
    log = root / "_delta_log"
    log.mkdir(parents=True)
    schema = pa.schema([pa.field("protocol", pa.struct([("minReaderVersion", pa.int32())])), pa.field("sidecar", pa.struct([("path", pa.string())]))])
    pq.write_table(pa.Table.from_pylist([{"protocol": {"minReaderVersion": 1}, "sidecar": None}, {"protocol": None, "sidecar": {"path": "x.parquet"}}], schema=schema),
                   log / f"{3:020d}.checkpoint.parquet")
    uri = local_to_uri(str(root))
    with pytest.raises(UnsupportedFeature, match="v2 checkpoints"):
        DeltaPlugin().load_table(storage_for(wh, uri), uri)


def test_checkpoint_map_columns_become_dicts(wh):
    root = wh / "cp_maps"
    log = root / "_delta_log"
    log.mkdir(parents=True)
    schema = pa.schema([
        pa.field("protocol", pa.struct([("minReaderVersion", pa.int32())])),
        pa.field("metaData", pa.struct([("schemaString", pa.string()), ("configuration", pa.map_(pa.string(), pa.string()))])),
        pa.field("add", pa.struct([("path", pa.string()), ("size", pa.int64()), ("partitionValues", pa.map_(pa.string(), pa.string()))])),
    ])
    rows_ = [{"protocol": {"minReaderVersion": 1}}, {"metaData": {"schemaString": json.dumps(SCHEMA), "configuration": {"example": "value"}}},
             {"add": {"path": "part.parquet", "size": 20, "partitionValues": {"region": "west"}}}]
    pq.write_table(pa.Table.from_pylist(rows_, schema=schema), log / f"{5:020d}.checkpoint.parquet")
    uri = local_to_uri(str(root))
    h = DeltaPlugin().load_table(storage_for(wh, uri), uri)
    assert h.table().properties["example"] == "value" and next(h.list_files()).partition == {"region": "west"}


# ================================================================== column mapping
def _mapped_schema(rename: bool = False) -> dict:
    name = "customer" if rename else "name"
    return {"type": "struct", "fields": [
        {"name": "id", "type": "long", "nullable": False, "metadata": {"delta.columnMapping.id": 1, "delta.columnMapping.physicalName": "col-aaa"}},
        {"name": "region", "type": "string", "nullable": True, "metadata": {"delta.columnMapping.id": 2, "delta.columnMapping.physicalName": "col-bbb"}},
        {"name": name, "type": "string", "nullable": True, "metadata": {"delta.columnMapping.id": 3, "delta.columnMapping.physicalName": "col-ccc"}},
    ]}


def test_column_mapping_uses_physical_names_for_partitions_and_statistics(wh):
    cfg = {"delta.columnMapping.mode": "name"}
    add = {"add": {"path": "p1.parquet", "size": 10, "partitionValues": {"col-bbb": "EU"},
                   "stats": json.dumps({"numRecords": 5, "minValues": {"col-aaa": 1}, "maxValues": {"col-aaa": 5}, "nullCount": {"col-aaa": 0}})}}
    add2 = {"add": {"path": "p2.parquet", "size": 10, "partitionValues": {"col-bbb": "US"},
                    "stats": json.dumps({"numRecords": 5, "minValues": {"col-aaa": 10}, "maxValues": {"col-aaa": 20}, "nullCount": {"col-aaa": 0}})}}
    h, _ = load(wh, "mapped", {0: [{"protocol": {"minReaderVersion": 2, "minWriterVersion": 5}},
                                 {"metaData": {"id": "m", "schemaString": json.dumps(_mapped_schema()), "partitionColumns": ["region"], "configuration": cfg}}, add, add2],
                                1: [{"metaData": {"id": "m", "schemaString": json.dumps(_mapped_schema(rename=True)), "partitionColumns": ["region"], "configuration": cfg}}, info(2)]})
    assert h.column_mapping_mode() == "name" and h.physical_columns()["region"] == "col-bbb"
    assert h.logical_partition(h.live["p1.parquet"]) == {"region": "EU"} and ds.partition_key(h, h.live["p1.parquet"]) == "region=EU"
    scan = pl.plan_scan(h, [{"column": "region", "op": "eq", "value": "EU"}])
    assert scan["skipped_by_partition"]["files"] == 1 and scan["remaining"]["files"] == 1
    scan = pl.plan_scan(h, [{"column": "id", "op": "gt", "value": "15"}])
    assert scan["skipped_by_statistics"]["files"] == 1
    changes = h.schema_history()
    assert [(c.change, c.old_name, c.new_name) for c in changes] == [("renamed", "name", "customer")]
    assert diff_schemas(h.schemas[0], h.schemas[0], by_id=True) == []


def test_without_column_mapping_a_rename_is_a_drop_and_an_add(wh):
    renamed = json.loads(json.dumps(SCHEMA))
    renamed["fields"][5]["name"] = "label"
    h, _ = load(wh, "nomap", {0: [PROTOCOL, meta(), info(1)], 1: [meta(schema=renamed), info(2)]})
    kinds = sorted((c.change, c.old_name or c.new_name) for c in h.schema_history())
    assert kinds == [("added", "label"), ("dropped", "name")]


def test_retyped_required_and_doc_changes_are_reported():
    old = delta_format.parse_schema(json.dumps({"fields": [{"name": "a", "type": "integer", "nullable": True, "metadata": {}}]}), 0)[0]
    new = delta_format.parse_schema(json.dumps({"fields": [{"name": "a", "type": "long", "nullable": False, "metadata": {"comment": "hi"}}]}), 1)[0]
    assert sorted(c.change for c in diff_schemas(old, new, by_id=False)) == ["doc_changed", "required_changed", "retyped"]


# ================================================================== deletion vectors
def test_z85_reference_vector_and_roundtrip():
    data = bytes([0x86, 0x4F, 0xD2, 0x6F, 0xB5, 0x59, 0xF7, 0x5B])
    assert delta_dv.z85_encode(data) == "HelloWorld" and delta_dv.z85_decode("HelloWorld") == data
    rnd = os.urandom(64)
    assert delta_dv.z85_decode(delta_dv.z85_encode(rnd)) == rnd
    with pytest.raises(MalformedFile):
        delta_dv.z85_decode("abcd")
    with pytest.raises(MalformedFile):
        delta_dv.z85_decode("abc~e")
    with pytest.raises(MalformedFile):
        delta_dv.z85_decode("#####")
    with pytest.raises(ValueError):
        delta_dv.z85_encode(b"abc")


def test_descriptor_validation_and_relative_path_resolution():
    u = uuid.UUID("12345678-1234-5678-1234-567812345678")
    encoded = delta_dv.z85_encode(u.bytes)
    assert len(encoded) == 20
    d = delta_dv.DeletionVectorDescriptor.from_action({"storageType": "u", "pathOrInlineDv": "ab" + encoded, "offset": 1, "sizeInBytes": 40, "cardinality": 3})
    assert d.resolve_path("s3://b/t") == f"s3://b/t/ab/deletion_vector_{u}.bin"
    assert delta_dv.DeletionVectorDescriptor.from_action({"storageType": "u", "pathOrInlineDv": encoded, "offset": 1, "sizeInBytes": 1, "cardinality": 1}).resolve_path("s3://b/t") == f"s3://b/t/deletion_vector_{u}.bin"
    assert delta_dv.DeletionVectorDescriptor.from_action({"storageType": "p", "pathOrInlineDv": "s3://other/x.bin", "offset": 1, "sizeInBytes": 1, "cardinality": 1}).resolve_path("s3://b/t") == "s3://other/x.bin"
    assert delta_dv.DeletionVectorDescriptor.from_action({"storageType": "i", "pathOrInlineDv": "abcde", "sizeInBytes": 1, "cardinality": 1}).resolve_path("s3://b/t") is None
    with pytest.raises(UnsupportedFeature):
        delta_dv.DeletionVectorDescriptor.from_action({"storageType": "x", "pathOrInlineDv": "a", "sizeInBytes": 1, "cardinality": 1})
    for bad in ({"storageType": "i", "pathOrInlineDv": "", "sizeInBytes": 1, "cardinality": 1}, {"storageType": "i", "pathOrInlineDv": "a", "sizeInBytes": -1, "cardinality": 1},
                {"storageType": "i", "pathOrInlineDv": "a", "sizeInBytes": 1, "cardinality": "1"}, {"storageType": "u", "pathOrInlineDv": "a", "sizeInBytes": 1, "cardinality": 1, "offset": -1}):
        with pytest.raises(MalformedFile):
            delta_dv.DeletionVectorDescriptor.from_action(bad)
    with pytest.raises(MalformedFile):
        delta_dv.DeletionVectorDescriptor.from_action("nope")
    short = delta_dv.DeletionVectorDescriptor("u", "short", 1, 1, 1)
    with pytest.raises(MalformedFile, match="too short"):
        short.resolve_path("s3://b/t")


def test_large_and_high_positions_roundtrip_through_a_vector_file(tmp_path):
    positions = [0, 1, 2, 70_000, 70_001, 2**33 + 5]
    content, offset, size = delta_dv.encode_file(positions)
    p = tmp_path / "t" / "deletion_vector_x.bin"
    p.parent.mkdir()
    p.write_bytes(content)
    from otflens.storage.base import AuthorizedStorage
    from otflens.storage.local import LocalStorage

    uri = local_to_uri(str(p))
    st = AuthorizedStorage(LocalStorage([str(tmp_path)]), [local_to_uri(str(tmp_path))])
    desc = delta_dv.DeletionVectorDescriptor("p", uri, offset, size, len(positions), 2**33 + 5)
    dec = delta_dv.read_deletion_vector(desc, "x", st)
    assert dec.cardinality == 6 and dec.ranges == [(0, 2), (70_000, 70_001), (2**33 + 5, 2**33 + 5)] and dec.crc_valid and dec.healthy and dec.max_position == 2**33 + 5


def test_the_reference_reader_agrees_with_both_vector_storage_styles(wh):
    fx = build_delta_table(wh, "dvref", checkpoint=False, small_appends=0)
    # build_delta_table already attached a file vector (3 rows) and an inline vector (2 rows); confirm they remove rows for the reference reader
    h = DeltaPlugin().load_table(storage_for(wh, fx.uri), fx.uri)
    assert table_rows(fx.path) == h.versions[-1].total_records
    kinds = {f.dv.storage_type for f in h.live.values() if f.dv}
    assert kinds == {"u", "i"}
    decoded = {f.dv.storage_type: h.read_dv(f) for f in h.live.values() if f.dv}
    assert decoded["u"].cardinality == 3 and decoded["u"].crc_valid and decoded["i"].cardinality == 2 and decoded["i"].crc_valid is None


def test_deletion_vector_integrity_failures_are_detected(wh):
    fx = build_delta_table(wh, "dvbad", checkpoint=False, small_appends=0, dv=False)
    adds = current_adds(fx.path)
    eu, us = (next(p for p, a in adds.items() if a["partitionValues"]["region"] == r) for r in ("EU", "US"))
    add_deletion_vector(fx.path, eu, [0, 1], corrupt_crc=True)
    add_deletion_vector(fx.path, us, [3], drop_file=True)
    h = DeltaPlugin().load_table(storage_for(wh, fx.uri), fx.uri)
    by_region = {f.partition["region"]: f for f in h.live.values()}
    assert h.read_dv(by_region["EU"]).crc_valid is False and not h.read_dv(by_region["EU"]).healthy
    with pytest.raises(Exception):  # noqa: B017 - missing object surfaces as a storage error
        h.read_dv(by_region["US"])
    out = ds.inspect_deletion_vector(h, by_region["EU"].path)
    assert out["decoded"]["crc_valid"] is False and out["decoded"]["healthy"] is False
    assert "error" in ds.inspect_deletion_vector(h, by_region["US"].path)
    with pytest.raises(NotFound):
        ds.inspect_deletion_vector(h, "nope.parquet")


def test_mismatching_descriptors_are_reported_not_trusted(wh):
    fx = build_delta_table(wh, "dvmis", checkpoint=False, small_appends=0, dv=False)
    adds = current_adds(fx.path)
    eu = next(p for p, a in adds.items() if a["partitionValues"]["region"] == "EU")
    version = add_deletion_vector(fx.path, eu, [0, 1, 2])
    log = fx.path / "_delta_log" / f"{version:020d}.json"
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    dv = lines[2]["add"]["deletionVector"]
    dv["cardinality"] = 99
    dv["maxRowIndex"] = 0
    log.write_text("\n".join(json.dumps(x) for x in lines))
    h = DeltaPlugin().load_table(storage_for(wh, fx.uri), fx.uri)
    dec = h.read_dv(next(f for f in h.live.values() if f.dv))
    assert dec.cardinality_matches is False and dec.max_row_index_matches is False and not dec.healthy
    lines[2]["add"]["deletionVector"]["sizeInBytes"] = 1
    log.write_text("\n".join(json.dumps(x) for x in lines))
    h = DeltaPlugin().load_table(storage_for(wh, fx.uri), fx.uri)
    with pytest.raises(MalformedFile, match="size mismatch"):
        h.read_dv(next(f for f in h.live.values() if f.dv))


def test_a_malformed_vector_descriptor_does_not_block_opening_the_table(wh):
    h, _ = basic(wh, "baddv", [afile("a.parquet", dv={"storageType": "z", "pathOrInlineDv": "x", "sizeInBytes": 1, "cardinality": 1}),
                              afile("b.parquet", dv={"storageType": "i", "pathOrInlineDv": "", "sizeInBytes": 1, "cardinality": 1})])
    assert len(h.live) == 2 and all(f.dv is None and f.dv_error for f in h.live.values()) and h.totals.dv_files == 0
    rep = run_delta_diagnostics(h, h.storage).to_dict()
    f = next(x for x in rep["findings"] if x["finding_id"].startswith("DELTA-014"))
    assert f["status"] == "fail" and f["severity"] == "critical" and "descriptor invalid" in f["evidence"][0]


def test_vectors_outside_the_authorised_location_are_not_read(wh):
    h, _ = basic(wh, "outside", [afile("a.parquet", dv={"storageType": "p", "pathOrInlineDv": local_to_uri(str(wh / "other" / "x.bin")), "offset": 1,
                                                       "sizeInBytes": 10, "cardinality": 1})])
    with pytest.raises(PathNotAuthorized):
        h.read_dv(next(iter(h.live.values())))
    assert ds.inspect_deletion_vector(h, "a.parquet")["error"]["code"] == "path_not_authorized"


def test_oversized_vectors_are_not_expanded():
    d = delta_dv.DeletionVectorDescriptor("i", "abcde", None, 1, delta_dv.MAX_DECODE_CARDINALITY + 1)
    with pytest.raises(UnsupportedFeature, match="decode limit"):
        delta_dv.read_deletion_vector(d, "x", None)
    with pytest.raises(UnsupportedFeature, match="Storage access"):
        delta_dv.read_deletion_vector(delta_dv.DeletionVectorDescriptor("u", "a" * 20, 1, 1, 1), "x", None)


# ================================================================== services
def test_summary_versions_and_version_detail(real):
    _, _, h = real
    s = ds.summary(h)
    assert s["counters"]["data_files"] == 5 and s["counters"]["total_records"] == 105 and s["counters"]["deletion_vector_files"] == 2
    assert s["protocol"]["reader_features"] == ["deletionVectors"] and s["partition_columns"] == ["region"] and s["log"]["latest_checkpoint"] == 4
    assert s["log"]["commits_since_checkpoint"] == 2 and s["log"]["history_complete"] and s["retention"]["target_file_bytes"] == 1024 * 1024 * 1024
    items, total = ds.list_versions(h, 0, 3)
    assert total == 7 and [i["version_id"] for i in items] == ["6", "5", "4"] and items[0]["is_current"] and items[2]["is_checkpoint"] is False
    assert ds.list_versions(h, 0, 10, "WRITE")[1] == 4
    d = ds.version_detail(h, 5)
    assert d["commit_info"]["operation"] == "DELETE" and d["action_counts"]["add"] == 1 and d["added_total"] == 1 and d["removed_total"] == 1
    assert d["raw_actions"][0]["commitInfo"]["engineInfo"] == "otflens-test" and d["version"]["summary"]["param.predicate"]
    assert ds.version_detail(h, 0, file_limit=1)["files_truncated"] is True
    with pytest.raises(MetadataError):
        ds.version_detail(h, 99)
    with pytest.raises(MetadataError):
        h.resolve_version("abc")


def test_trimmed_actions_and_configuration_changes(wh):
    big = afile("a.parquet")
    big["add"]["stats"] = "x" * 1000
    h, _ = load(wh, "cfg", {0: [PROTOCOL, meta(), info(1), big], 1: [meta(**{"delta.appendOnly": "true"}), info(2)]})
    assert ds.version_detail(h, 0)["raw_actions"][3]["add"]["stats"].endswith("(truncated)")
    assert ds.version_detail(h, 1)["configuration_changes"] == {"delta.appendOnly": {"old": None, "new": "true"}}
    assert ds.version_detail(h, 0)["raw_actions_truncated"] is False


def test_file_explorer_filters_sorting_and_grouping(real):
    _, _, h = real
    allf = ds.files(h)
    assert allf["total"] == 5 and allf["items"][0]["partition_key"].startswith("region=")
    assert ds.files(h, has_dv=True)["total"] == 2 and ds.files(h, has_dv=False)["total"] == 3
    assert ds.files(h, partition_contains="eu")["total"] >= 1 and ds.files(h, path_contains="region=US")["total"] == 1
    assert ds.files(h, min_size=10**9)["total"] == 0 and ds.files(h, max_size=10**9)["total"] == 5 and ds.files(h, has_stats=False)["total"] == 0
    assert ds.files(h, added_in_version=0)["total"] == 1  # the US file entered at version 0; the EU original was rewritten at version 4
    assert ds.files(h, added_in_version=4)["total"] == 1 and ds.files(h)["items"][0]["version_changed"] >= ds.files(h)["items"][0]["version_added"]
    by_size = ds.files(h, sort="size", desc=True)["items"]
    assert [i["size_bytes"] for i in by_size] == sorted((i["size_bytes"] for i in by_size), reverse=True)
    assert ds.files(h, with_stats=True)["items"][0]["stats"]["numRecords"] >= 1
    old = ds.files(h, version=0)
    assert old["total"] == 2 and old["version"] == "0"
    page = ds.files(h, offset=1, limit=2)
    assert len(page["items"]) == 2 and page["total"] == 5
    groups = ds.files(h, group_by="partition", sort="files", desc=True)
    assert {g["key"] for g in groups["items"]} == {"region=EU", "region=US", "region=AP"} and sum(g["files"] for g in groups["items"]) == 5
    assert {g["key"] for g in ds.files(h, group_by="deletion_vector")["items"]} == {"none", "with deletion vector"}
    assert ds.files(h, group_by="version")["total"] >= 2
    with pytest.raises(ValidationFailed):
        ds.files(h, group_by="bogus")
    with pytest.raises(ValidationFailed):
        ds.files(h, sort="bogus")


def test_removed_files_are_listed_alongside_or_instead_of_active_ones(real):
    _, _, h = real
    gone = ds.files(h, status="removed")
    assert gone["total"] == len(h.tombstones) >= 1 and {i["status"] for i in gone["items"]} == {"removed"}
    assert all(i["removed_in_version"] >= i["version_added"] for i in gone["items"] if i["version_added"] is not None)
    both = ds.files(h, status="all")
    assert both["total"] == 5 + gone["total"] and {i["status"] for i in both["items"]} == {"active", "removed"}
    assert {i["status"] for i in ds.files(h)["items"]} == {"active"}
    assert ds.files(h, status="removed", path_contains="zzz")["total"] == 0
    assert ds.files(h, status="removed", version=0)["total"] == 0  # nothing had been removed yet
    assert sum(g["files"] for g in ds.files(h, status="all", group_by="version")["items"]) == both["total"]
    with pytest.raises(ValidationFailed):
        ds.files(h, status="bogus")


def test_file_detail_shows_history_stats_and_storage_state(real):
    fx, st, h = real
    dv_file = next(f for f in h.live.values() if f.dv and f.dv.storage_type == "u")
    d = ds.file_detail(h, dv_file.path, st)
    assert d["state"] == "live" and d["file"]["deletion_vector"]["cardinality"] == 3 and d["storage"]["exists"] and d["storage"]["size_matches_log"]
    assert [x["action"] for x in d["history"]][-2:] == ["remove", "add"] and d["history"][-1]["deletion_vector"]["storageType"] == "u"
    assert d["file"]["stats"]["numRecords"] >= 1
    removed = next(iter(h.tombstones.values()))
    assert ds.file_detail(h, removed.path, st)["state"] == "removed"
    assert ds.file_detail(h, dv_file.uri, st)["state"] == "live"
    (fx.path / dv_file.path).unlink()
    assert ds.file_detail(h, dv_file.path, st)["storage"]["exists"] is False
    with pytest.raises(NotFound):
        ds.file_detail(h, "missing.parquet", st)
    assert ds.resolve_file_uri(h, dv_file.path) == dv_file.uri and ds.resolve_file_uri(h, "other") == "other"


def test_deletion_vector_listing_orders_by_size(real):
    _, _, h = real
    out = ds.deletion_vectors(h)
    assert out["files_with_vectors"] == 2 and out["deleted_rows"] == 5 and [i["deleted_rows"] for i in out["items"]] == [3, 2]
    assert {i["storage_type"] for i in out["items"]} == {"file (relative)", "inline"} and out["items"][1]["location"] is None and not out["truncated"]
    assert ds.deletion_vectors(h, version=4)["files_with_vectors"] == 0 and ds.deletion_vectors(h, limit=1)["truncated"] is True


def test_comparing_versions_reports_files_vectors_schema_config_and_operations(real):
    _, _, h = real
    c = ds.compare(h, 3, 6)
    assert c["direction"] == "forward" and c["versions_between"] == 3 and c["operations_between"] == {"DELETE": 3}
    assert c["deletion_vector_changes_total"] == 1 and c["totals"]["delta"]["deleted_rows"] == 5 and c["totals"]["delta"]["records"] == -10  # the EU file was rewritten, not just vectored
    back = ds.compare(h, 6, 3)
    assert back["direction"] == "backward" and back["totals"]["delta"]["deleted_rows"] == -5
    assert ds.compare(h, 2, 2)["added_total"] == 0 and not ds.compare(h, 2, 2)["protocol_changed"]
    wide = ds.compare(h, 0, 6, limit=1)
    assert wide["truncated"] is True and len(wide["added_files"]) == 1 and wide["partition_columns"]["changed"] is False


def test_comparison_detects_schema_configuration_and_protocol_changes(wh):
    changed = json.loads(json.dumps(SCHEMA))
    changed["fields"].append({"name": "extra", "type": "string", "nullable": True, "metadata": {}})
    h, _ = load(wh, "cmp", {0: [PROTOCOL, meta(), info(1), afile("a.parquet")],
                           1: [{"protocol": {"minReaderVersion": 2, "minWriterVersion": 5}}, meta(schema=changed, **{"delta.appendOnly": "true"}), info(2), rm("a.parquet", 2), afile("b.parquet")]})
    c = ds.compare(h, 0, 1)
    assert [x["change"] for x in c["schema_changes"]] == ["added"] and c["protocol_changed"] and c["configuration_changes"]["delta.appendOnly"]["new"] == "true"
    assert c["added_total"] == 1 and c["removed_total"] == 1
    assert ds.version_detail(h, 1)["schema_changes"][0]["new_name"] == "extra"
    changes = h.table().capabilities
    assert changes.has_schema_evolution and h.protocol_at(0)["minReaderVersion"] == 1 and h.protocol_at(1)["minReaderVersion"] == 2


def test_partition_evolution_is_visible(wh):
    h, _ = load(wh, "pevo", {0: [PROTOCOL, meta(partition=["region"]), info(1)], 1: [meta(partition=["day"]), info(2)]})
    assert h.partition_columns == [["region"], ["day"]] and h.table().capabilities.has_partition_evolution
    assert ds.compare(h, 0, 1)["partition_columns"]["changed"] is True and h.partition_columns_at(0) == ["region"]


def test_analytics_cover_sizes_partitions_vectors_growth_and_commits(real):
    _, _, h = real
    a = ds.analytics(h)
    assert a["files"]["count"] == 5 and sum(b["files"] for b in a["files"]["histogram"]) == 5 and a["files"]["histogram"][0]["label"] == "< 1 MiB"
    assert a["partitions"]["count"] == 3 and a["deletion_vectors"] == {"files": 2, "deleted_rows": 5, "high_ratio_files": 0}
    assert len(a["growth"]) == 7 and a["growth"][-1]["records"] == 105 and {c["operation"] for c in a["commits"]["operations"]} == {"WRITE", "DELETE"}
    assert sum(d["commits"] for d in a["commits"]["per_day"]) == 7 and ds.analytics(h, 0)["files"]["count"] == 2


def test_analytics_of_an_empty_table(wh):
    empty, _ = load(wh, "empty", {0: [PROTOCOL, meta(), info(1)]})
    a = ds.analytics(empty)
    assert a["files"]["count"] == 0 and a["files"]["median"] is None and a["partitions"]["count"] == 0 and a["partitions"]["skew_ratio"] is None


def test_interval_and_target_size_parsing(wh):
    assert ds.parse_interval_hours("interval 7 days") == 168 and ds.parse_interval_hours("INTERVAL 2 hours") == 2 and ds.parse_interval_hours("1 week") == 168
    assert ds.parse_interval_hours("interval 30 minutes") == 0.5 and ds.parse_interval_hours("garbage") is None and ds.parse_interval_hours(None) is None
    for cfg, expected in (({"delta.targetFileSize": "128mb"}, 128 * 1024 * 1024), ({"delta.targetFileSize": "1g"}, 1024**3), ({"delta.targetFileSize": "5000"}, 5000),
                          ({}, 1024**3), ({"delta.targetFileSize": "weird"}, 1024**3)):
        h, _ = basic(wh, f"t{abs(hash(str(cfg)))}", [], **cfg)
        assert ds.target_file_bytes(h) == expected


def test_storage_comparison_finds_missing_unreferenced_and_removed_files(wh):
    fx = build_delta_table(wh, "stor")
    st = storage_for(wh, fx.uri)
    h = DeltaPlugin().load_table(st, fx.uri)
    base = ds.storage_comparison(h, st)
    assert base["listed"] and base["missing_total"] == 0 and base["unreferenced_total"] == 0 and base["removed_still_present_total"] == 1
    orphan = fx.path / "region=EU" / "leftover.parquet"
    orphan.write_bytes(b"x" * 500)
    old = time.time() - 30 * 86400
    os.utime(orphan, (old, old))
    fresh = fx.path / "fresh.parquet"
    fresh.write_bytes(b"y")
    (fx.path / "_hidden.tmp").write_bytes(b"z")
    victim = next(f for f in h.live.values() if not f.dv)
    (fx.path / victim.path).unlink()
    dv_file = next(fx.path.glob("deletion_vector_*.bin"))
    dv_file.unlink()
    out = ds.storage_comparison(h, st)
    assert out["missing_total"] == 1 and out["missing_files"][0]["path"] == victim.path and out["missing_dv_total"] == 1
    assert out["unreferenced_total"] == 1 and out["unreferenced_bytes"] == 500 and out["recent_unreferenced_skipped"] == 1
    capped = ds.storage_comparison(h, st, max_objects=1)
    assert capped["truncated"] is True and capped["missing_total"] == 0 and capped["live_files_found"] <= 1
    listing = ds.list_table_objects(h, st)
    assert all("_delta_log" not in k and "_hidden" not in k for k in listing.objects)


def test_listing_failures_are_reported(real):
    fx, _, h = real
    from otflens.storage.base import AuthorizedStorage
    from otflens.storage.local import LocalStorage

    elsewhere = AuthorizedStorage(LocalStorage([str(fx.path.parent)]), ["file:///nowhere"])
    out = ds.storage_comparison(h, elsewhere)
    assert out["listed"] is False and out["listing_error"]


# ================================================================== planners
def _scan(h, *preds):
    return pl.plan_scan(h, [{"column": c, "op": o, "value": v} for c, o, v in preds])


def test_partition_pruning_handles_equality_lists_inequality_and_nulls(wh):
    h, _ = basic(wh, "pp", [afile("eu.parquet", region="EU"), afile("us.parquet", region="US"), afile("ap.parquet", region="AP"), afile("nul.parquet", region=None)])
    assert _scan(h, ("region", "eq", "EU"))["remaining"]["files"] == 1
    assert _scan(h, ("region", "in", "EU, US"))["remaining"]["files"] == 2
    assert _scan(h, ("region", "ne", "EU"))["remaining"]["files"] == 2  # a null partition is not "not EU"
    assert _scan(h, ("region", "is_null", None))["remaining"]["files"] == 1 and _scan(h, ("region", "not_null", None))["remaining"]["files"] == 3
    assert _scan(h, ("region", "ge", "B"))["remaining"]["files"] == 2 and _scan(h, ("region", "lt", "B"))["remaining"]["files"] == 1
    r = _scan(h, ("region", "eq", "EU"))
    assert r["skipped_by_partition"]["files"] == 3 and r["pruning_ratio"] == 0.75 and r["skipped_samples"][0]["stage"] == "partition"
    assert r["estimated_bytes_saved"] == 3000 and r["disclaimer"]


def test_statistics_pruning_for_numbers_dates_timestamps_decimals_and_nulls(wh):
    def s(lo, hi, col, nulls=0):
        return dict(minv={col: lo}, maxv={col: hi}, nulls={col: nulls})
    h, _ = basic(wh, "sp", [
        afile("n1.parquet", **s(1, 10, "id")), afile("n2.parquet", **s(11, 20, "id")), afile("n3.parquet", **s(21, 30, "id")),
        afile("d1.parquet", **s("2026-01-01", "2026-01-31", "day")), afile("d2.parquet", **s("2026-02-01", "2026-02-28", "day")),
        afile("t1.parquet", **s("2026-01-01T00:00:00.000Z", "2026-01-02T00:00:00.000Z", "ts")),
        afile("m1.parquet", **s(1.5, 9.5, "amount")), afile("m2.parquet", **s(10.5, 99.5, "amount")),
        afile("nl.parquet", minv={}, maxv={}, nulls={"id": 100}, records=100),
        afile("nn.parquet", **s(1, 100, "id", nulls=0)),
    ])
    def remaining(*preds):
        return set(h.live) - {x["path"] for x in pl.plan_scan(h, [{"column": c, "op": o, "value": v} for c, o, v in preds])["skipped_samples"]}
    assert "n1.parquet" not in remaining(("id", "gt", "15")) and "n3.parquet" in remaining(("id", "gt", "15"))
    assert "n3.parquet" not in remaining(("id", "lt", "21")) and "n2.parquet" in remaining(("id", "le", "11"))
    assert "n1.parquet" not in remaining(("id", "ge", "11")) and "n2.parquet" not in remaining(("id", "eq", "5")) and "n1.parquet" in remaining(("id", "eq", "5"))
    assert "n1.parquet" not in remaining(("id", "in", "15, 25")) and "n2.parquet" in remaining(("id", "in", "15, 25"))
    assert "nl.parquet" not in remaining(("id", "eq", "5"))  # an all-null column can never equal a value
    assert "nl.parquet" in remaining(("id", "is_null", None)) and "n1.parquet" not in remaining(("id", "is_null", None))
    assert "nl.parquet" not in remaining(("id", "not_null", None)) and "n1.parquet" in remaining(("id", "not_null", None))
    assert "d1.parquet" not in remaining(("day", "gt", "2026-02-10")) and "d2.parquet" in remaining(("day", "gt", "2026-02-10"))
    assert "m1.parquet" not in remaining(("amount", "gt", "20.00")) and "m2.parquet" in remaining(("amount", "gt", "20.00"))
    assert "m2.parquet" not in remaining(("amount", "lt", "10.00"))
    # timestamp maxima are only known to the millisecond, so a bound equal to the maximum cannot prune
    assert "t1.parquet" in remaining(("ts", "gt", "2026-01-02T00:00:00Z")) and "t1.parquet" not in remaining(("ts", "gt", "2026-01-02T00:00:01Z"))
    assert "t1.parquet" in remaining(("ts", "ge", "2026-01-02 00:00:00")) and "t1.parquet" not in remaining(("ts", "lt", "2025-12-31T00:00:00Z"))


def test_pruning_is_conservative_when_statistics_cannot_prove_anything(wh):
    long_max = "x" * 32
    h, _ = basic(wh, "cons", [
        afile("nostats.parquet", stats=False),
        afile("trunc.parquet", minv={"name": "a"}, maxv={"name": long_max}, nulls={"name": 0}),
        afile("short.parquet", minv={"name": "a"}, maxv={"name": "m"}, nulls={"name": 0}),
        afile("bad.parquet", minv={"id": "not-a-number"}, maxv={"id": "x"}),
    ])
    kept = lambda *p: {x for x in h.live} - {s["path"] for s in pl.plan_scan(h, [{"column": c, "op": o, "value": v} for c, o, v in p])["skipped_samples"]}  # noqa: E731
    assert "nostats.parquet" in kept(("id", "eq", "1")) and "bad.parquet" in kept(("id", "eq", "1"))
    assert "trunc.parquet" in kept(("name", "gt", "y"))  # a 32-character maximum may be truncated, so it cannot prune upward
    assert "short.parquet" not in kept(("name", "gt", "y")) and "trunc.parquet" not in kept(("name", "lt", "a"))
    assert _scan(h, ("name", "eq", "zzz"))["remaining"]["files"] == 3 and _scan(h, ("id", "eq", "1"))["files_without_statistics"] == 1


def test_scan_validation_errors(wh):
    h, _ = basic(wh, "val", [afile("a.parquet")])
    for pred, msg in (({"column": "id", "op": "like", "value": "1"}, "Unsupported operator"), ({"column": "ghost", "op": "eq", "value": "1"}, "Unknown or non-scalar"),
                      ({"column": "id", "op": "eq", "value": "abc"}, "not valid for type"), ({"column": "id", "op": "eq"}, "A value is required"),
                      ({"column": "day", "op": "eq", "value": "not-a-date"}, "not valid for type")):
        with pytest.raises(ValidationFailed, match=msg):
            pl.plan_scan(h, [pred])
    assert pl.plan_scan(h, [])["remaining"]["files"] == 1


def test_scan_reports_deletion_vector_obligations_and_logical_rows(real):
    _, _, h = real
    r = pl.plan_scan(h, [])
    assert r["remaining_files_with_deletion_vectors"] == 2 and r["remaining_deleted_rows"] == 5 and r["total_records"] == 105
    assert pl.plan_scan(h, [{"column": "region", "op": "eq", "value": "EU"}], version=0)["total_candidate_files"] == 2
    ranged = pl.plan_scan(h, [{"column": "id", "op": "gt", "value": "1000"}])
    assert ranged["skipped_by_statistics"]["files"] == 2 and ranged["remaining"]["files"] == 3


def test_compaction_packs_small_files_per_partition(wh):
    mib = 1024 * 1024
    files = [afile(f"eu{i}.parquet", size=10 * mib, region="EU") for i in range(5)] + [afile("us0.parquet", size=10 * mib, region="US"),
                                                                                       afile("big.parquet", size=900 * mib, region="US")]
    h, _ = basic(wh, "cmp1", files)
    plan = pl.plan_compaction(h, target_bytes=25 * mib, min_file_bytes=64 * mib)
    assert plan["files_before"] == 7 and plan["files_rewritten"] == 4 and plan["files_written"] == 2 and plan["files_after"] == 5
    assert plan["partitions_affected"] == 1 and plan["single_file_bins_skipped"] == 2 and not plan["already_compact"]  # EU: bins of 2,2 and a lone file; US: lone file
    assert plan["bytes_rewritten"] == 40 * mib and plan["partitions"][0]["partition"] == "region=EU" and plan["partitions"][0]["files_after"] == 3
    assert plan["rewrite_fraction"] == pytest.approx(40 / (50 + 10 + 900) * 1.0 + 0.0, rel=0.2)
    done = pl.plan_compaction(h, target_bytes=25 * mib, min_file_bytes=1)
    assert done["already_compact"] and done["files_rewritten"] == 0
    with pytest.raises(ValidationFailed):
        pl.plan_compaction(h, min_input_files=1)


def test_compaction_accounts_for_deleted_rows(real):
    _, _, h = real
    plan = pl.plan_compaction(h, target_bytes=10**9, min_file_bytes=10**9)
    assert plan["files_rewritten"] == 3 and plan["rewritten_files_with_deletion_vectors"] == 1  # the EU bin; the US file (4% deleted) is alone and below the 5% threshold
    assert plan["estimated_bytes_written"] < plan["bytes_rewritten"] and any("deletion vectors" in n for n in plan["notes"]) and plan["deletion_vector_rewrite_ratio"] == 0.05
    eager = pl.plan_compaction(h, target_bytes=10**9, min_file_bytes=10**9, dv_rewrite_ratio=0.01)
    assert eager["files_rewritten"] == 4 and eager["rewritten_files_with_deletion_vectors"] == 2 and eager["single_file_bins_skipped"] == 1
    assert pl.plan_compaction(h, version=0, target_bytes=10**9, min_file_bytes=10**9)["files_before"] == 2


def test_vacuum_simulation_uses_retention_listing_and_version_impact(wh):
    now = 10 * DAY
    root = wh / "vac"
    h_files = {"live.parquet": 100, "old_removed.parquet": 200, "recent_removed.parquet": 300}
    commit(root, 0, [PROTOCOL, meta(**{"delta.deletedFileRetentionDuration": "interval 2 days"}), info(1 * DAY), afile("old_removed.parquet", size=200), afile("recent_removed.parquet", size=300)])
    commit(root, 1, [info(2 * DAY), rm("old_removed.parquet", 2 * DAY, 200), afile("live.parquet", size=100)])
    commit(root, 2, [info(9 * DAY), rm("recent_removed.parquet", 9 * DAY, 300)])
    for name, size in h_files.items():
        (root / name).write_bytes(b"x" * size)
        t = (now - (5 * DAY if name != "recent_removed.parquet" else DAY / 2)) / 1000
        os.utime(root / name, (t, t))
    (root / "orphan.parquet").write_bytes(b"o" * 50)
    os.utime(root / "orphan.parquet", ((now - 4 * DAY) / 1000,) * 2)
    (root / "young_orphan.parquet").write_bytes(b"y")
    os.utime(root / "young_orphan.parquet", ((now - DAY / 4) / 1000,) * 2)
    uri = local_to_uri(str(root))
    st = storage_for(wh, uri)
    h = DeltaPlugin().load_table(st, uri)
    plan = pl.plan_vacuum(h, st, now_ms=now)
    assert plan["mode"] == "listing" and plan["retention_hours"] == 48 and plan["configured_retention_hours"] == 48
    paths = {s["path"].rsplit("/", 1)[-1]: s for s in plan["samples"]}
    assert set(paths) == {"old_removed.parquet", "orphan.parquet"} and plan["deletable_files"] == 2 and plan["deletable_bytes"] == 250
    assert paths["old_removed.parquet"]["reason"] == "removed from table" and paths["orphan.parquet"]["reason"] == "not referenced by the table"
    assert plan["removed_files_past_retention"] == 1 and plan["removed_files_within_retention"] == 1 and plan["next_files_become_deletable_ms"] == 9 * DAY + 2 * DAY
    impact = plan["time_travel_impact"]
    assert impact["affected_versions"] == [0] and impact["current_version_readable"] and impact["earliest_fully_readable_version"] == 1
    long = pl.plan_vacuum(h, st, retention_hours=24 * 30, now_ms=now)
    assert long["deletable_files"] == 0 and long["time_travel_impact"]["versions_that_become_unreadable"] == 0 and long["time_travel_impact"]["earliest_fully_readable_version"] == 0
    short = pl.plan_vacuum(h, st, retention_hours=1, now_ms=now)
    assert short["deletable_files"] == 4 and short["warnings"] and sorted(short["time_travel_impact"]["affected_versions"]) == [0, 1]  # even the 6-hour-old orphan is past a 1-hour retention
    assert any("168-hour" in w for w in short["warnings"]) and any("delta.deletedFileRetentionDuration" in w for w in short["warnings"])
    with pytest.raises(ValidationFailed):
        pl.plan_vacuum(h, st, retention_hours=-1)


def test_vacuum_without_a_listing_estimates_from_the_log(wh):
    h, root = load(wh, "vaclog", {0: [PROTOCOL, meta(), info(1000), afile("a.parquet", size=40)], 1: [info(2000), rm("a.parquet", 2000, 40), afile("b.parquet")]})
    plan = pl.plan_vacuum(h, h.storage, use_listing=False, now_ms=10 * DAY)
    assert plan["mode"] == "log_only" and plan["deletable_files"] == 1 and plan["deletable_bytes"] == 40 and any("object listing" in w for w in plan["warnings"])
    capped = pl.plan_vacuum(h, h.storage, max_objects=1000, now_ms=10 * DAY, listing=ds.ObjectListing({}, truncated=True))
    assert capped["mode"] == "log_only" and any("too many objects" in w for w in capped["warnings"])
    failed = pl.plan_vacuum(h, h.storage, now_ms=10 * DAY, listing=ds.ObjectListing({}, error="boom"))
    assert failed["mode"] == "log_only" and any("boom" in w for w in failed["warnings"])


def test_delete_impact_distinguishes_dropped_partial_and_untouched_files(wh):
    h, _ = basic(wh, "di", [
        afile("eu1.parquet", region="EU", minv={"id": 1}, maxv={"id": 10}, nulls={"id": 0}),
        afile("eu2.parquet", region="EU", minv={"id": 11}, maxv={"id": 50}, nulls={"id": 0}),
        afile("us1.parquet", region="US", minv={"id": 1}, maxv={"id": 10}, nulls={"id": 0}),
        afile("us2.parquet", region="US", records=40, minv={"id": 5}, maxv={"id": 60}, nulls={"id": 3}),
    ])
    r = pl.analyze_delete_impact(h, [{"column": "region", "op": "eq", "value": "EU"}])
    assert r["files_dropped"]["files"] == 2 and r["files_dropped"]["rows"] == 200 and r["files_untouched"] == 2 and r["files_possibly_affected"]["files"] == 0
    r = pl.analyze_delete_impact(h, [{"column": "id", "op": "lt", "value": "11"}])
    assert r["files_dropped"]["files"] == 2 and r["files_untouched"] == 1 and r["files_possibly_affected"]["files"] == 1  # us2 has nulls and a wider range
    assert r["rows_deleted_lower_bound"] == 200 and r["rows_deleted_upper_bound"] == 240 and r["mode"] == "copy_on_write" and r["bytes_to_rewrite"] == 1000
    r = pl.analyze_delete_impact(h, [{"column": "region", "op": "eq", "value": "US"}, {"column": "id", "op": "gt", "value": "20"}])
    assert r["files_dropped"]["files"] == 0 and r["files_possibly_affected"]["files"] == 1 and r["files_untouched"] == 3
    everything = pl.analyze_delete_impact(h, [])
    assert everything["files_dropped"]["files"] == 4 and everything["rows_deleted_upper_bound"] == 340
    assert pl.analyze_delete_impact(h, [{"column": "id", "op": "is_null", "value": None}])["files_dropped"]["files"] == 0
    assert pl.analyze_delete_impact(h, [{"column": "id", "op": "not_null", "value": None}])["files_dropped"]["files"] == 3  # us2 has nulls
    assert pl.analyze_delete_impact(h, [{"column": "id", "op": "ne", "value": "999"}])["files_dropped"]["files"] == 3


def test_delete_impact_with_deletion_vectors_rewrites_nothing(real):
    _, _, h = real
    r = pl.analyze_delete_impact(h, [{"column": "id", "op": "ge", "value": "1000"}])
    assert r["mode"] == "deletion_vectors" and r["bytes_to_rewrite"] == 0 and r["deletion_vectors_enabled"] and "deletion vector" in r["explanation"]
    assert r["files_with_existing_deletion_vectors"] >= 0 and r["dropped_samples"]


def test_delete_impact_string_bounds_never_claim_full_matches(wh):
    h, _ = basic(wh, "dis", [afile("s.parquet", minv={"name": "a"}, maxv={"name": "c"}, nulls={"name": 0})])
    r = pl.analyze_delete_impact(h, [{"column": "name", "op": "lt", "value": "z"}])
    assert r["files_dropped"]["files"] == 0 and r["files_possibly_affected"]["files"] == 1


# ================================================================== diagnostics
def _report(h, **kw):
    return run_delta_diagnostics(h, h.storage, **kw).to_dict()


def _finding(report, prefix):
    return [f for f in report["findings"] if f["finding_id"].startswith(prefix)]


def test_a_healthy_table_has_no_failures_and_every_check_reports(real):
    _, _, h = real
    rep = _report(h)
    assert rep["health"]["overall"] == 100 and len(rep["ran"]) == 15 and {f["status"] for f in rep["findings"]} <= {"pass", "not_applicable"}
    assert rep["snapshot_id"] == "6" and rep["storage_comparison"]["listed"] and set(rep["health"]["dimensions"]) == {"metadata", "layout", "delete", "statistics"}


def test_log_checkpointing_findings(wh):
    h, _ = load(wh, "nocp", {v: ([PROTOCOL, meta()] if v == 0 else []) + [info(v)] for v in range(60)})
    f = _finding(_report(h, include_storage=False), "DELTA-001")[0]
    assert f["status"] == "fail" and f["severity"] == "medium" and f["measured"]["commits_since_checkpoint"] == 60 and "no checkpoint" in f["evidence"][1]
    f = _finding(_report(h, include_storage=False, thresholds={"delta_commits_since_checkpoint_high": 10}), "DELTA-001")[0]
    assert f["severity"] == "high"
    h2, _ = load(wh, "fewcommits", {0: [PROTOCOL, meta(), info(0)]})
    assert _finding(_report(h2, include_storage=False), "DELTA-001")[0]["status"] == "pass"


def test_missing_data_and_vector_files_are_critical(wh):
    fx = build_delta_table(wh, "miss")
    st = storage_for(wh, fx.uri)
    h = DeltaPlugin().load_table(st, fx.uri)
    victim = next(f for f in h.live.values() if not f.dv)
    (fx.path / victim.path).unlink()
    next(fx.path.glob("deletion_vector_*.bin")).unlink()
    rep = _report(h)
    data = next(f for f in _finding(rep, "DELTA-002") if f["finding_id"].endswith("data"))
    vec = next(f for f in _finding(rep, "DELTA-002") if f["finding_id"].endswith("deletion-vectors"))
    assert data["severity"] == vec["severity"] == "critical" and victim.path in data["evidence"][0]
    assert rep["health"]["dimensions"]["metadata"]["score"] == 60  # one penalty per diagnostic: its worst finding (critical = 40)
    integrity = _finding(rep, "DELTA-014")
    assert any(f["finding_id"].endswith("unreadable") and f["severity"] == "high" for f in integrity)


def test_corrupt_vectors_are_critical_and_heavy_vectors_are_flagged(wh):
    fx = build_delta_table(wh, "corrupt", dv=False, checkpoint=False)
    adds = current_adds(fx.path)
    eu = next(p for p, a in adds.items() if a["partitionValues"]["region"] == "EU")
    add_deletion_vector(fx.path, eu, list(range(0, 30)), corrupt_crc=True)
    h = DeltaPlugin().load_table(storage_for(wh, fx.uri), fx.uri)
    rep = _report(h)
    bad = next(f for f in _finding(rep, "DELTA-014") if f["finding_id"].endswith("corrupt"))
    assert bad["severity"] == "critical" and "checksum mismatch" in bad["evidence"][0]
    ratio = _finding(rep, "DELTA-013")[0]
    assert ratio["status"] == "fail" and ratio["measured"]["heavy_files"] == 1 and ratio["recommendation"].startswith("Rewrite")


def test_small_files_oversized_files_and_unbalanced_sizes(wh):
    mib = 1024 * 1024
    files = [afile(f"s{i}.parquet", size=mib, region=f"R{i % 3}") for i in range(12)] + [afile("huge.parquet", size=3000 * mib, region="R0")]
    h, _ = basic(wh, "sizes", files)
    rep = _report(h, include_storage=False)
    small = _finding(rep, "DELTA-006")[0]
    assert small["status"] == "fail" and small["severity"] == "high" and small["measured"]["small_files"] == 12
    assert _finding(rep, "DELTA-007")[0]["status"] == "fail" and _finding(rep, "DELTA-007")[0]["measured"]["oversized"] == 1
    assert _finding(rep, "DELTA-010")[0]["status"] == "fail"
    few, _ = basic(wh, "few", [afile("a.parquet", size=1)])
    assert _finding(_report(few, include_storage=False), "DELTA-006")[0]["status"] == "not_applicable"


def test_partition_skew_and_over_partitioning(wh):
    skew = [afile(f"a{i}.parquet", region="HOT", size=10**8) for i in range(40)] + [afile(f"p{i}.parquet", region=f"R{i}", size=10**8) for i in range(6)]
    h, _ = basic(wh, "skew", skew)
    f = _finding(_report(h, include_storage=False), "DELTA-008")[0]
    assert f["status"] == "fail" and f["measured"]["largest_partition"] == "region=HOT" and f["measured"]["ratio"] == 40
    many = [afile(f"p{i}.parquet", region=f"R{i}", size=1000) for i in range(150)]
    h2, _ = basic(wh, "many", many)
    g = _finding(_report(h2, include_storage=False), "DELTA-009")[0]
    assert g["status"] == "fail" and g["measured"]["partitions"] == 150
    unpartitioned, _ = load(wh, "unp", {0: [PROTOCOL, meta(partition=[]), info(1), afile("a.parquet")]})
    rep = _report(unpartitioned, include_storage=False)
    assert _finding(rep, "DELTA-008")[0]["status"] == "not_applicable" and _finding(rep, "DELTA-009")[0]["status"] == "not_applicable"


def test_tiny_commit_bursts_ignore_rewrites(wh):
    versions = {0: [PROTOCOL, meta(), info(1000), afile("seed.parquet", records=10)]}
    for i in range(1, 13):
        versions[i] = [info(1000 + i * 1000), afile(f"t{i}.parquet", records=5)]
    h, _ = load(wh, "burst", versions)
    f = _finding(_report(h, include_storage=False), "DELTA-011")[0]
    assert f["status"] == "fail" and f["measured"]["largest_burst"] >= 10 and len(f["affected_snapshots"]) >= 10
    rewrites = {0: [PROTOCOL, meta(), info(1000), afile("seed.parquet", records=10)]}
    for i in range(1, 13):
        rewrites[i] = [info(1000 + i * 1000, "DELETE"), rm("seed.parquet" if i == 1 else f"t{i - 1}.parquet", 1000 + i * 1000), afile(f"t{i}.parquet", records=5)]
    h2, _ = load(wh, "rewrites", rewrites)
    assert _finding(_report(h2, include_storage=False), "DELTA-011")[0]["status"] == "pass"


def test_statistics_findings(wh):
    files = [afile(f"n{i}.parquet", stats=False) for i in range(3)] + [afile(f"ok{i}.parquet") for i in range(7)]
    bad = afile("bad.parquet")
    bad["add"]["stats"] = "{not json"
    h, _ = basic(wh, "stats", files + [bad])
    rep = _report(h, include_storage=False)
    missing = next(f for f in _finding(rep, "DELTA-015") if f["finding_id"].endswith("missing"))
    invalid = next(f for f in _finding(rep, "DELTA-015") if f["finding_id"].endswith("invalid"))
    assert missing["measured"]["without_stats"] == 3 and invalid["severity"] == "high" and invalid["affected_files"] == ["bad.parquet"]
    empty, _ = load(wh, "nofiles", {0: [PROTOCOL, meta(), info(1)]})
    assert _finding(_report(empty, include_storage=False), "DELTA-015")[0]["status"] == "not_applicable"


def test_retention_configuration_findings(wh):
    h, _ = basic(wh, "ret", [], **{"delta.deletedFileRetentionDuration": "interval 1 hour", "delta.logRetentionDuration": "interval 30 minutes"})
    found = {f["finding_id"] for f in _finding(_report(h, include_storage=False), "DELTA-004")}
    assert found == {"DELTA-004.deleted-files", "DELTA-004.log-shorter"}
    ok, _ = basic(wh, "retok", [], **{"delta.deletedFileRetentionDuration": "interval 7 days"})
    assert _finding(_report(ok, include_storage=False), "DELTA-004")[0]["status"] == "pass"


def test_external_files_and_unreferenced_files_and_vacuum_backlog(wh):
    fx = build_delta_table(wh, "hyg", dv=False, checkpoint=True)
    st = storage_for(wh, fx.uri)
    h = DeltaPlugin().load_table(st, fx.uri)
    old = time.time() - 40 * 86400
    junk = fx.path / "region=EU" / "junk.parquet"
    junk.write_bytes(b"j" * 4000)
    os.utime(junk, (old, old))
    v4 = fx.path / "_delta_log" / f"{4:020d}.json"  # make the rewritten file's removal old enough that VACUUM may delete it
    v4.write_text(v4.read_text().replace('"deletionTimestamp":', '"deletionTimestamp":1,"ignored":'))
    for tomb in DeltaPlugin().load_table(st, fx.uri).tombstones.values():
        os.utime(Path(tomb.uri.replace("file:///", "").replace("file://", "")), (old, old))
    h = DeltaPlugin().load_table(st, fx.uri)
    assert all(t.deletion_timestamp == 1 for t in h.tombstones.values())
    rep = _report(h)
    unref = _finding(rep, "DELTA-005")[0]
    assert unref["status"] == "fail" and unref["measured"]["files"] == 1 and unref["severity"] in ("low", "medium")
    backlog = _finding(rep, "DELTA-012")[0]
    assert backlog["status"] == "fail" and backlog["measured"]["deletable_files"] >= 2
    assert _finding(rep, "DELTA-003")[0]["status"] == "pass"
    ext, _ = load(wh, "ext", {0: [PROTOCOL, meta(), info(1), afile("a.parquet"), afile(local_to_uri(str(wh / "elsewhere" / "x.parquet")))]})
    e = _finding(_report(ext, include_storage=False), "DELTA-003")[0]
    assert e["status"] == "fail" and e["measured"]["files"] == 1


def test_storage_checks_are_skipped_without_storage_access_or_for_old_versions(real):
    _, st, h = real
    rep = run_delta_diagnostics(h, None).to_dict()
    assert {f["status"] for f in _finding(rep, "DELTA-002") + _finding(rep, "DELTA-005") + _finding(rep, "DELTA-012") + _finding(rep, "DELTA-014")} == {"skipped"}
    old = run_delta_diagnostics(h, st, version=3).to_dict()
    skipped = _finding(old, "DELTA-002")[0]
    assert skipped["status"] == "skipped" and "latest version" in skipped["description"] and old["snapshot_id"] == "3" and old["storage_comparison"] is None
    assert run_delta_diagnostics(h, st, include_storage=False).to_dict()["storage_comparison"] is None
    with pytest.raises(MetadataError):
        run_delta_diagnostics(h, st, version=99)


def test_a_crashing_check_is_reported_not_hidden(real, monkeypatch):
    _, _, h = real
    from otflens.services import delta_diagnostics as dd

    monkeypatch.setattr(dd.SmallFiles, "run", lambda self, ctx: (_ for _ in ()).throw(RuntimeError("boom")))
    f = _finding(_report(h), "DELTA-006")[0]
    assert f["status"] == "skipped" and "RuntimeError: boom" in f["description"]


def test_progress_and_cancellation_are_honoured(real):
    _, st, h = real
    seen: list[float] = []
    run_delta_diagnostics(h, st, progress=lambda f, m: seen.append(f))
    assert seen[0] <= 0.2 and seen[-1] == 1.0 and seen == sorted(seen)

    class Cancelled(Exception):
        pass

    def cancel():
        raise Cancelled

    with pytest.raises(Cancelled):
        run_delta_diagnostics(h, st, cancel=cancel)


# ================================================================== SQL templates
def test_sql_templates_for_spark_and_trino(real):
    fx, _, h = real
    spark = delta_sql.generate(h, "spark", 4)
    ids = {t["id"]: t for t in spark["templates"]}
    assert ids["version"]["sql"].endswith("VERSION AS OF 4") and ids["optimize"]["sql"].startswith("OPTIMIZE") and "WHERE region" in ids["optimize"]["sql"]
    assert ids["vacuum-dry"]["sql"].endswith("DRY RUN") and ids["purge"]["sql"].endswith("APPLY (PURGE)") and ids["restore"]["destructive"] and not ids["version"]["destructive"]
    assert ids["read"]["sql"].startswith(f"SELECT * FROM delta.`{fx.uri}`") and "TIMESTAMP AS OF '20" in ids["timestamp"]["sql"] and "not enabled" in ids["changes"]["notes"]
    trino = delta_sql.generate(h, "TRINO")
    tids = {t["id"]: t for t in trino["templates"]}
    assert "FOR VERSION AS OF 6" in tids["version"]["sql"] and "$history" in tids["history"]["sql"] and tids["vacuum"]["destructive"]
    assert "UTC'" in tids["timestamp"]["sql"] and "EXECUTE optimize" in tids["optimize"]["sql"] and "not executed" in trino["disclaimer"]
    teradata = delta_sql.generate(h, "teradata", 4)
    td = {t["id"]: t for t in teradata["templates"]}
    assert td["read"]["sql"] == "SELECT TOP 100 * FROM <datalake>.<database>.<table>;"
    assert {key for key, value in td.items() if value["destructive"]} == {"insert", "update", "delete"}
    assert td["version"]["sql"] == "SELECT TOP 100 * FROM <datalake>.<database>.<table> FOR SNAPSHOT AS OF '4';"
    assert "deletion vector" in td["delete"]["notes"] and "Only the version" in teradata["disclaimer"]
    assert {"filter", "group", "explain", "show-table"} <= td.keys()
    with pytest.raises(ValidationFailed, match="Unsupported engine"):
        delta_sql.generate(h, "oracle")


def test_sql_for_catalog_tables_uses_the_identifier_and_skips_unavailable_features(wh):
    h, _ = basic(wh, "plain", [afile("a.parquet")])
    h.ident = "sales.orders"
    ids = {t["id"]: t for t in delta_sql.generate(h, "spark")["templates"]}
    assert ids["read"]["sql"] == "SELECT * FROM sales.orders LIMIT 100" and "purge" not in ids
    td = {t["id"]: t for t in delta_sql.generate(h, "TERADATA")["templates"]}
    assert td["read"]["sql"] == 'SELECT TOP 100 * FROM <datalake>."sales"."orders";'
    assert td["delete"]["sql"] == 'DELETE FROM <datalake>."sales"."orders" WHERE <condition>;'
    assert td["version"]["sql"] == 'SELECT TOP 100 * FROM <datalake>."sales"."orders" FOR SNAPSHOT AS OF \'0\';'
    h.ident = 'sales.ord"ers'
    td = delta_sql.generate(h, "teradata")
    assert '"ord""ers"' in td["templates"][0]["sql"]
    cdf, _ = basic(wh, "cdf", [afile("a.parquet")], **{"delta.enableChangeDataFeed": "true"})
    assert "not enabled" not in {t["id"]: t for t in delta_sql.generate(cdf, "spark")["templates"]}["changes"]["notes"]


def test_teradata_datalake_name_is_quoted_and_validated(wh):
    h, _ = basic(wh, "plain", [afile("a.parquet")])
    h.ident = "DR_delta.T1"
    result = delta_sql.generate(h, "teradata", datalake=' ss255379_datalake_delta ')
    assert all('"ss255379_datalake_delta"."DR_delta"."T1"' in t["sql"] for t in result["templates"])
    assert "Replace <datalake>" not in result["disclaimer"]
    quoted = delta_sql.generate(h, "teradata", datalake='lake"; DROP TABLE x;--')
    assert all('"lake""; DROP TABLE x;--"."DR_delta"."T1"' in t["sql"] for t in quoted["templates"])
    for invalid in ("   ", "a" * 129, "lake\nname"):
        with pytest.raises(ValidationFailed):
            delta_sql.generate(h, "teradata", datalake=invalid)
    with pytest.raises(ValidationFailed):
        delta_sql.generate(h, "spark", datalake="lake")


@pytest.mark.parametrize("add_first", [False, True])
def test_dv_rewrite_reconciles_old_and_new_file_in_either_action_order(wh, add_first):
    dv1 = {"storageType": "i", "pathOrInlineDv": "00000", "sizeInBytes": 1, "cardinality": 1}
    dv2 = {"storageType": "i", "pathOrInlineDv": "00001", "sizeInBytes": 1, "cardinality": 2}
    remove_first = rm("a.parquet", 2)
    remove_second = rm("a.parquet", 3)
    remove_second["remove"]["deletionVector"] = dv1

    def pair(add, remove):
        return [add, remove] if add_first else [remove, add]

    h, _ = load(wh, "dv-order", {
        0: [PROTOCOL, meta(), info(1), afile("a.parquet", records=10)],
        1: [info(2)] + pair(afile("a.parquet", records=10, dv=dv1), remove_first),
        2: [info(3)] + pair(afile("a.parquet", records=10, dv=dv2), remove_second),
    })
    assert h.state_at(0)[0]["a.parquet"].dv is None
    assert h.state_at(1)[0]["a.parquet"].dv.cardinality == 1
    assert h.state_at(2)[0]["a.parquet"].dv.cardinality == 2
    assert h.live["a.parquet"].first_version == 0
    assert h.tombstones == {}
    assert h.totals.files == 1 and h.totals.records == 8 and h.totals.dv_rows == 2
    assert ds.deletion_vectors(h)["deleted_rows"] == 2
    assert h.lifecycle()["a.parquet"] == [(0, None)]
    assert ds.compare(h, 0, 2)["deletion_vector_changes_total"] == 1


def test_lifecycle_tracks_readds_and_removals(wh):
    h, _ = load(wh, "life", {0: [PROTOCOL, meta(), info(1), afile("a.parquet")], 1: [info(2), rm("a.parquet", 2)], 2: [info(3), afile("a.parquet")], 3: [info(4), afile("b.parquet")]})
    assert h.lifecycle()["a.parquet"] == [(0, 1), (2, None)] and h.lifecycle()["b.parquet"] == [(3, None)]
    assert h.tombstones == {} and set(h.live) == {"a.parquet", "b.parquet"}


def test_readding_a_live_file_replaces_it_without_double_counting(wh):
    h, _ = load(wh, "readd", {0: [PROTOCOL, meta(), info(1), afile("a.parquet", size=10, records=5)], 1: [info(2), afile("a.parquet", size=30, records=9)]})
    assert h.totals.files == 1 and h.totals.bytes == 30 and h.totals.records == 9 and h.versions[-1].total_records == 9


def test_records_are_unknown_when_any_file_lacks_row_counts(wh):
    h, _ = basic(wh, "unk", [afile("a.parquet"), afile("b.parquet", stats=False)])
    assert h.versions[-1].total_records is None and ds.summary(h)["counters"]["records_complete"] is False and ds.summary(h)["counters"]["files_without_row_counts"] == 1
    assert ds.overview_payload("ref", h)["counters"]["total_records"] is None
    assert ds.analytics(h)["partitions"]["count"] == 1


def test_overview_payload_matches_the_shared_layout_shape(real):
    _, _, h = real
    o = ds.overview_payload("1~abc", h)
    assert o["table_ref"] == "1~abc" and o["table"]["format"] == "delta" and o["counters"]["snapshots"] == 7 and o["counters"]["delete_files"] == 2
    assert o["current_snapshot"]["id"] == "6" and o["current_snapshot"]["operation"] == "DELETE" and o["index_ready"] is True


# ================================================================== transaction log files
def test_log_listing_shows_commits_checkpoint_and_marker_with_their_state(real):
    fx, st, h = real
    out = ds.log_files(h, st)
    by_name = {i["name"]: i for i in out["items"]}
    assert [i["version"] for i in out["items"] if i["kind"] == "commit"] == [6, 5, 4, 3, 2, 1, 0]
    assert out["summary"]["commits"] == 7 and out["summary"]["checkpoint_versions"] == [4] and out["summary"]["latest_checkpoint"] == 4
    assert out["summary"]["has_last_checkpoint"] and out["summary"]["missing_commit_files"] == [] and out["summary"]["history_complete"]
    assert by_name[f"{6:020d}.json"]["state"] == "replayed" and by_name[f"{6:020d}.json"]["actions"] == len(h.commits[6]) and by_name[f"{6:020d}.json"]["commit_time_ms"]
    cp = by_name[f"{4:020d}.checkpoint.parquet"]
    assert cp["kind"] == "checkpoint" and cp["state"] == "available" and cp["parts"] == 1 and cp["size_bytes"] > 0 and "full commit history" in cp["note"]
    assert by_name["_last_checkpoint"]["kind"] == "last_checkpoint" and by_name["_last_checkpoint"]["state"] == "informational"
    assert out["items"][0]["version"] == 6 and out["summary"]["bytes"] == sum(i["size_bytes"] for i in out["items"])


def test_log_listing_when_the_table_was_rebuilt_from_a_checkpoint(wh):
    fx = build_delta_table(wh, "logcp")
    for v in range(0, 4):
        (fx.path / "_delta_log" / f"{v:020d}.json").unlink()
    st = storage_for(wh, fx.uri)
    h = DeltaPlugin().load_table(st, fx.uri)
    out = ds.log_files(h, st)
    by_name = {i["name"]: i for i in out["items"]}
    assert by_name[f"{4:020d}.checkpoint.parquet"]["state"] == "baseline"
    assert by_name[f"{4:020d}.json"]["state"] == "not read" and "covered by the checkpoint" in by_name[f"{4:020d}.json"]["note"]
    assert by_name[f"{5:020d}.json"]["state"] == "replayed"
    assert out["summary"]["first_commit_file"] == 4 and out["summary"]["loaded_from_checkpoint"] == 4 and not out["summary"]["history_complete"]


class _StubHandle:
    """Just enough of a table handle for listing a log directory that is not itself a loadable table."""

    def __init__(self, root: Path) -> None:
        self.location = local_to_uri(str(root))
        self.commits: dict = {}
        self.versions: list = []
        self.checkpoint_version = None
        self.history_complete = True


def test_log_listing_classifies_every_kind_of_object_and_reports_gaps(wh):
    from otflens.formats.delta import classify_log_file

    root = wh / "logkinds"
    for v in (0, 1, 2):
        commit(root, v, ([PROTOCOL, meta()] if v == 0 else []) + [info(v + 1)])
    log = root / "_delta_log"
    (log / f"{1:020d}.crc").write_text('{"tableSizeBytes": 1}')
    (log / f"{0:020d}.{2:020d}.compacted.json").write_text("{}")
    (log / "_sidecars").mkdir()
    (log / "_sidecars" / "abc.parquet").write_bytes(b"x")
    (log / "_commits").mkdir()
    (log / "_commits" / f"{3:020d}.uuid.json").write_text("{}")
    (log / f"{2:020d}.checkpoint.abcd.parquet").write_bytes(b"x")
    (log / "notes.txt").write_text("hi")
    (log / f"{9:020d}.json").write_text("{}")  # a commit far ahead: versions 3-8 are missing
    st = storage_for(wh, local_to_uri(str(root)))
    out = ds.log_files(_StubHandle(root), st)
    kinds = {i["name"]: i for i in out["items"]}
    assert kinds[f"{1:020d}.crc"]["kind"] == "crc" and kinds[f"{0:020d}.{2:020d}.compacted.json"]["end_version"] == 2
    assert kinds["_sidecars/abc.parquet"]["kind"] == "sidecar" and kinds["_sidecars/abc.parquet"]["state"] == "unsupported"
    assert kinds[f"_commits/{3:020d}.uuid.json"]["kind"] == "staged_commit" and kinds[f"{2:020d}.checkpoint.abcd.parquet"]["kind"] == "checkpoint_v2"
    assert kinds["notes.txt"]["kind"] == "other" and kinds["notes.txt"]["state"] == "informational"
    assert out["summary"]["missing_commit_files"] == [3, 4, 5, 6, 7, 8] and out["summary"]["crc_files"] == 1 and out["summary"]["compacted_files"] == 1
    assert classify_log_file(f"{4:020d}.checkpoint.{2:010d}.{3:010d}.parquet") == {"kind": "checkpoint", "version": 4, "end_version": None, "part": 2, "parts": 3, "format": "parquet"}


def test_commit_file_content_has_action_counts_and_trimmed_statistics(real):
    _, st, h = real
    c = ds.log_file_content(h, st, f"{5:020d}.json")
    assert c["content_type"] == "actions" and c["action_counts"] == {"commitInfo": 1, "remove": 1, "add": 1} and c["total"] == 3 and not c["truncated"]
    assert c["version"] == 5 and c["label"] == "JSON commit" and c["actions"][0]["commitInfo"]["operation"] == "DELETE"
    assert ds.log_file_content(h, st, f"{0:020d}.json", limit=2)["truncated"] is True and len(ds.log_file_content(h, st, f"{0:020d}.json", limit=2)["actions"]) == 2
    long = ds.log_file_content(h, st, f"{0:020d}.json")
    adds = [a["add"] for a in long["actions"] if "add" in a]
    assert adds and all(isinstance(a["stats"], str) for a in adds)


def test_checkpoint_content_shows_schema_counts_and_readable_rows(real):
    _, st, h = real
    c = ds.log_file_content(h, st, f"{4:020d}.checkpoint.parquet", limit=50)
    assert c["content_type"] == "checkpoint" and c["action_counts"]["add"] == 5 and c["action_counts"]["protocol"] == 1 and c["action_counts"]["metaData"] == 1
    assert {"add", "remove", "metaData", "protocol"} <= {col["name"] for col in c["columns"]} and c["rows_total"] >= 7 and c["row_groups"] >= 1 and not c["is_baseline"]
    adds = [r["add"] for r in c["rows"] if "add" in r]
    assert adds and isinstance(adds[0]["partitionValues"], dict) and all(None not in r.values() for r in c["rows"])  # null columns are dropped, maps become objects
    assert any("protocol" in r for r in c["rows"]) and any("metaData" in r for r in c["rows"])
    assert ds.log_file_content(h, st, f"{4:020d}.checkpoint.parquet", limit=2)["truncated"] is True


def test_small_json_files_are_shown_as_json(real):
    fx, st, h = real
    marker = ds.log_file_content(h, st, "_last_checkpoint")
    assert marker["content_type"] == "json" and marker["content"]["version"] == 4 and marker["label"] == "_last_checkpoint"
    (fx.path / "_delta_log" / f"{6:020d}.crc").write_text('{"tableSizeBytes": 123}')
    assert ds.log_file_content(h, st, f"{6:020d}.crc")["content"] == {"tableSizeBytes": 123}


def test_log_file_content_rejects_bad_names_and_unreadable_files(real):
    fx, st, h = real
    for bad in ("", "../secret.json", "a/../b", "/abs.json", "a\\b.json", "a//b.json", "./x"):
        with pytest.raises(ValidationFailed):
            ds.log_file_content(h, st, bad)
    with pytest.raises(NotFound):
        ds.log_file_content(h, st, f"{99:020d}.json")
    (fx.path / "_delta_log" / f"{7:020d}.json").write_text("{not json")
    with pytest.raises(MalformedFile, match="not valid JSON"):
        ds.log_file_content(h, st, f"{7:020d}.json")
    (fx.path / "_delta_log" / f"{8:020d}.checkpoint.parquet").write_bytes(b"not parquet")
    with pytest.raises(MalformedFile, match="not a readable Parquet"):
        ds.log_file_content(h, st, f"{8:020d}.checkpoint.parquet")
    (fx.path / "_delta_log" / "weird.bin").write_bytes(b"x")
    assert ds.log_file_content(h, st, "weird.bin")["content_type"] == "unsupported"


def test_log_files_cannot_escape_the_table_through_the_name(real):
    fx, st, h = real
    (fx.path.parent / "outside.json").write_text('{"secret": true}')
    with pytest.raises(ValidationFailed):
        ds.log_file_content(h, st, "../../outside.json")


def test_log_file_size_limits_are_enforced(real, monkeypatch):
    _, st, h = real
    monkeypatch.setattr(ds, "MAX_JSON_LOG_BYTES", 10)
    with pytest.raises(Exception, match="exceeds"):
        ds.log_file_content(h, st, f"{0:020d}.json")
