"""Parse Iceberg table metadata JSON (V1, V2, V3) into typed structures. Nothing is invented:
fields that are absent stay None so diagnostics can tell "missing" from "zero"."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from otflens.domain.models import (
    Field_,
    PartitionField,
    PartitionSpec,
    Ref,
    Schema,
    SortField,
    SortOrder,
    Version,
)
from otflens.errors import MetadataError, UnsupportedFeature
from otflens.formats.iceberg.types import type_to_str

SUPPORTED_VERSIONS = (1, 2, 3)
_METADATA_NAME = re.compile(r"^(\d+)-[0-9a-fA-F-]{36}(\.gz)?\.metadata\.json(\.gz)?$|^v?(\d+)(\.gz)?\.metadata\.json(\.gz)?$")


def metadata_file_version(path: str) -> int | None:
    name = path.rstrip("/").rsplit("/", 1)[-1]
    m = _METADATA_NAME.match(name)
    if not m:
        return None
    return int(m.group(1) or m.group(4))


def _field_from_json(f: dict[str, Any]) -> Field_:
    t = f["type"]
    children: list[Field_] = []
    if isinstance(t, dict):
        kind = t.get("type")
        if kind == "struct":
            children = [_field_from_json(c) for c in t.get("fields", [])]
        elif kind == "list":
            children = [Field_(id=t["element-id"], name="element", type=type_to_str(t["element"]),
                               required=bool(t.get("element-required", False)),
                               children=_nested_children(t["element"]))]
        elif kind == "map":
            children = [
                Field_(id=t["key-id"], name="key", type=type_to_str(t["key"]), required=True, children=_nested_children(t["key"])),
                Field_(id=t["value-id"], name="value", type=type_to_str(t["value"]),
                       required=bool(t.get("value-required", False)), children=_nested_children(t["value"])),
            ]
    return Field_(
        id=f["id"], name=f["name"], type=type_to_str(t), required=bool(f.get("required", False)), doc=f.get("doc"),
        children=children, initial_default=f.get("initial-default"), write_default=f.get("write-default"),
    )


def _nested_children(t: Any) -> list[Field_]:
    if isinstance(t, dict) and t.get("type") == "struct":
        return [_field_from_json(c) for c in t.get("fields", [])]
    if isinstance(t, dict) and t.get("type") in ("list", "map"):
        return _field_from_json({"id": -1, "name": "_", "type": t}).children
    return []


def schema_from_json(s: dict[str, Any], default_id: int = 0) -> Schema:
    return Schema(
        schema_id=s.get("schema-id", default_id),
        fields=[_field_from_json(f) for f in s.get("fields", [])],
        identifier_field_ids=s.get("identifier-field-ids", []),
    )


def spec_from_json(s: dict[str, Any]) -> PartitionSpec:
    return PartitionSpec(
        spec_id=s.get("spec-id", 0),
        fields=[
            PartitionField(field_id=f.get("field-id"), source_id=f.get("source-id"), name=f["name"], transform=f["transform"])
            for f in s.get("fields", [])
        ],
    )


def sort_order_from_json(s: dict[str, Any]) -> SortOrder:
    return SortOrder(
        order_id=s.get("order-id", 0),
        fields=[
            SortField(source_id=f["source-id"], transform=f["transform"], direction=f["direction"], null_order=f["null-order"])
            for f in s.get("fields", [])
        ],
    )


@dataclass
class SnapshotMeta:
    snapshot_id: int
    parent_snapshot_id: int | None
    sequence_number: int | None
    timestamp_ms: int
    manifest_list: str | None
    manifests: list[str]  # V1 inline manifest list
    summary: dict[str, str]
    schema_id: int | None
    first_row_id: int | None = None
    added_rows: int | None = None
    key_id: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def summary_int(self, key: str) -> int | None:
        v = self.summary.get(key)
        try:
            return int(v) if v is not None else None
        except ValueError:
            return None


@dataclass
class IcebergMetadata:
    raw: dict[str, Any]
    metadata_location: str | None
    format_version: int
    table_uuid: str | None
    location: str
    last_sequence_number: int | None
    last_updated_ms: int | None
    last_column_id: int | None
    last_partition_id: int | None
    current_schema_id: int
    schemas: list[Schema]
    default_spec_id: int
    specs: list[PartitionSpec]
    default_sort_order_id: int
    sort_orders: list[SortOrder]
    properties: dict[str, str]
    current_snapshot_id: int | None
    snapshots: list[SnapshotMeta]
    snapshot_log: list[dict[str, Any]]
    metadata_log: list[dict[str, Any]]
    refs: dict[str, dict[str, Any]]
    statistics: list[dict[str, Any]]
    partition_statistics: list[dict[str, Any]]
    next_row_id: int | None = None
    encryption_keys: list[dict[str, Any]] = field(default_factory=list)

    # ----- helpers
    def snapshot(self, snapshot_id: int | str | None) -> SnapshotMeta | None:
        if snapshot_id is None:
            return None
        sid = int(snapshot_id)
        return next((s for s in self.snapshots if s.snapshot_id == sid), None)

    @property
    def current_snapshot(self) -> SnapshotMeta | None:
        return self.snapshot(self.current_snapshot_id)

    def schema(self, schema_id: int | None) -> Schema | None:
        return next((s for s in self.schemas if s.schema_id == schema_id), None)

    @property
    def current_schema(self) -> Schema | None:
        return self.schema(self.current_schema_id)

    def spec(self, spec_id: int) -> PartitionSpec | None:
        return next((s for s in self.specs if s.spec_id == spec_id), None)

    @property
    def current_spec(self) -> PartitionSpec | None:
        return self.spec(self.default_spec_id)

    def ancestry(self, snapshot_id: int | None) -> list[SnapshotMeta]:
        """Snapshot and ancestors (newest first); stops at dangling parents / cycles."""
        out, seen = [], set()
        cur = self.snapshot(snapshot_id)
        while cur and cur.snapshot_id not in seen:
            out.append(cur)
            seen.add(cur.snapshot_id)
            cur = self.snapshot(cur.parent_snapshot_id)
        return out

    def ref_list(self) -> list[Ref]:
        refs = []
        for name, r in self.refs.items():
            refs.append(Ref(
                name=name, kind=r.get("type", "branch"), version_id=str(r["snapshot-id"]),
                max_ref_age_ms=r.get("max-ref-age-ms"), max_snapshot_age_ms=r.get("max-snapshot-age-ms"),
                min_snapshots_to_keep=r.get("min-snapshots-to-keep"),
            ))
        return refs

    def to_versions(self) -> list[Version]:
        out = []
        for s in sorted(self.snapshots, key=lambda x: (x.timestamp_ms, x.snapshot_id)):
            sm = s.summary
            out.append(Version(
                version_id=str(s.snapshot_id), parent_id=str(s.parent_snapshot_id) if s.parent_snapshot_id is not None else None,
                timestamp_ms=s.timestamp_ms, operation=sm.get("operation"), summary=sm, schema_id=s.schema_id,
                manifest_list=s.manifest_list, sequence_number=s.sequence_number,
                added_files=s.summary_int("added-data-files"), removed_files=s.summary_int("deleted-data-files"),
                added_records=s.summary_int("added-records"), deleted_records=s.summary_int("deleted-records"),
                total_records=s.summary_int("total-records"), total_bytes=s.summary_int("total-files-size"),
                total_data_files=s.summary_int("total-data-files"), total_delete_files=s.summary_int("total-delete-files"),
                first_row_id=s.first_row_id,
            ))
        return out


def parse_metadata(raw: dict[str, Any], metadata_location: str | None = None) -> IcebergMetadata:
    if not isinstance(raw, dict):
        raise MetadataError("Metadata document is not a JSON object")
    fv = raw.get("format-version")
    if fv is None:
        raise MetadataError("Metadata has no 'format-version'", hint="This does not look like an Iceberg metadata.json file.")
    if fv not in SUPPORTED_VERSIONS:
        raise UnsupportedFeature(
            f"Iceberg format version {fv} is not supported by this build",
            hint=f"Supported versions: {', '.join(map(str, SUPPORTED_VERSIONS))}.",
        )
    if "location" not in raw:
        raise MetadataError("Metadata has no table 'location'")

    # schemas (V1 may only have 'schema')
    if "schemas" in raw:
        schemas = [schema_from_json(s, i) for i, s in enumerate(raw["schemas"])]
        current_schema_id = raw.get("current-schema-id", schemas[0].schema_id if schemas else 0)
    elif "schema" in raw:
        schemas = [schema_from_json(raw["schema"], 0)]
        current_schema_id = schemas[0].schema_id
    else:
        raise MetadataError("Metadata contains neither 'schemas' nor 'schema'")

    if "partition-specs" in raw:
        specs = [spec_from_json(s) for s in raw["partition-specs"]]
        default_spec_id = raw.get("default-spec-id", specs[0].spec_id if specs else 0)
    else:  # V1: 'partition-spec' is a list of fields
        specs = [spec_from_json({"spec-id": 0, "fields": raw.get("partition-spec", [])})]
        default_spec_id = 0

    sort_orders = [sort_order_from_json(s) for s in raw.get("sort-orders", [])]

    snapshots: list[SnapshotMeta] = []
    for s in raw.get("snapshots", []) or []:
        snapshots.append(SnapshotMeta(
            snapshot_id=s["snapshot-id"], parent_snapshot_id=s.get("parent-snapshot-id"), sequence_number=s.get("sequence-number"),
            timestamp_ms=s["timestamp-ms"], manifest_list=s.get("manifest-list"), manifests=s.get("manifests", []) or [],
            summary={str(k): str(v) for k, v in (s.get("summary") or {}).items()}, schema_id=s.get("schema-id"),
            first_row_id=s.get("first-row-id"), added_rows=s.get("added-rows"), key_id=s.get("key-id"), raw=s,
        ))

    refs = dict(raw.get("refs") or {})
    cur = raw.get("current-snapshot-id")
    if cur is not None and cur == -1:
        cur = None
    if "main" not in refs and cur is not None:
        refs["main"] = {"snapshot-id": cur, "type": "branch"}

    return IcebergMetadata(
        raw=raw, metadata_location=metadata_location, format_version=fv, table_uuid=raw.get("table-uuid"), location=raw["location"],
        last_sequence_number=raw.get("last-sequence-number"), last_updated_ms=raw.get("last-updated-ms"),
        last_column_id=raw.get("last-column-id"), last_partition_id=raw.get("last-partition-id"),
        current_schema_id=current_schema_id, schemas=schemas, default_spec_id=default_spec_id, specs=specs,
        default_sort_order_id=raw.get("default-sort-order-id", 0), sort_orders=sort_orders,
        properties={str(k): str(v) for k, v in (raw.get("properties") or {}).items()},
        current_snapshot_id=cur, snapshots=snapshots, snapshot_log=raw.get("snapshot-log", []) or [],
        metadata_log=raw.get("metadata-log", []) or [], refs=refs, statistics=raw.get("statistics", []) or [],
        partition_statistics=raw.get("partition-statistics", []) or [], next_row_id=raw.get("next-row-id"),
        encryption_keys=raw.get("encryption-keys", []) or [],
    )


def parse_metadata_bytes(data: bytes, metadata_location: str | None = None) -> IcebergMetadata:
    import gzip

    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    try:
        raw = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MetadataError("Metadata file is not valid JSON", hint=f"Parser said: {exc}") from exc
    return parse_metadata(raw, metadata_location)
