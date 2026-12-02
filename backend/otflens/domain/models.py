"""Format-independent domain model. Frontend and services only ever see these types."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TableFormat(StrEnum):
    ICEBERG = "iceberg"
    DELTA = "delta"
    HUDI = "hudi"


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class FindingStatus(StrEnum):
    FAIL = "fail"  # problem detected
    PASS = "pass"  # check ran and the table is healthy
    NOT_APPLICABLE = "not_applicable"  # format/capability does not support the check
    SKIPPED = "skipped"  # could not run (e.g. missing data) - never counted as failure


class FileType(StrEnum):
    DATA = "data"
    POSITION_DELETE = "position_delete"
    EQUALITY_DELETE = "equality_delete"
    DELETION_VECTOR = "deletion_vector"
    MANIFEST = "manifest"
    MANIFEST_LIST = "manifest_list"
    METADATA = "metadata"
    STATISTICS = "statistics"
    PARTITION_STATISTICS = "partition_statistics"
    OTHER = "other"


class FileRole(StrEnum):
    LIVE = "live"
    HISTORICAL = "historical"  # referenced only by older snapshots
    ORPHAN = "orphan"
    MISSING = "missing"
    OUTSIDE_LOCATION = "outside_location"
    DELETE = "delete_file"
    METADATA = "metadata_file"
    STATISTICS = "statistics_file"
    UNKNOWN = "unknown"  # existence/reference not established


class EntryStatus(StrEnum):
    EXISTING = "existing"
    ADDED = "added"
    DELETED = "deleted"


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=False, populate_by_name=True)


# ------------------------------------------------------------------ schema


class Field_(_Base):
    """A schema field identified by a stable field id."""

    id: int
    name: str
    type: str
    required: bool = False
    doc: str | None = None
    children: list[Field_] = Field(default_factory=list)  # nested struct members / list element / map key,value
    initial_default: Any = None
    write_default: Any = None


Field_.model_rebuild()


class Schema(_Base):
    schema_id: int
    fields: list[Field_]
    identifier_field_ids: list[int] = Field(default_factory=list)

    def flat(self) -> dict[int, tuple[str, Field_]]:
        """field id -> (dotted path, field) including nested members."""
        out: dict[int, tuple[str, Field_]] = {}

        def walk(fields: list[Field_], prefix: str) -> None:
            for f in fields:
                path = f"{prefix}{f.name}"
                out[f.id] = (path, f)
                walk(f.children, path + ".")

        walk(self.fields, "")
        return out

    def all_field_ids(self) -> list[int]:
        """Every field id including duplicates (duplicates are reported by diagnostics, not rejected)."""

        def walk(fields: list[Field_]) -> list[int]:
            ids: list[int] = []
            for f in fields:
                ids.append(f.id)
                ids.extend(walk(f.children))
            return ids

        return walk(self.fields)


class PartitionField(_Base):
    field_id: int | None = None  # partition field id (1000+)
    source_id: int
    name: str
    transform: str


class PartitionSpec(_Base):
    spec_id: int
    fields: list[PartitionField]


class SortField(_Base):
    source_id: int
    transform: str
    direction: str
    null_order: str


class SortOrder(_Base):
    order_id: int
    fields: list[SortField]


# ------------------------------------------------------------------ versions / refs


class Version(_Base):
    """Iceberg snapshot / Delta commit / Hudi instant."""

    version_id: str
    parent_id: str | None = None
    timestamp_ms: int
    operation: str | None = None
    summary: dict[str, str] = Field(default_factory=dict)
    schema_id: int | None = None
    manifest_list: str | None = None
    sequence_number: int | None = None
    added_files: int | None = None
    removed_files: int | None = None
    added_records: int | None = None
    deleted_records: int | None = None
    total_records: int | None = None
    total_bytes: int | None = None
    total_data_files: int | None = None
    total_delete_files: int | None = None
    first_row_id: int | None = None

    @property
    def timestamp(self) -> datetime:
        return datetime.fromtimestamp(self.timestamp_ms / 1000, tz=UTC)


class Ref(_Base):
    name: str
    kind: str  # branch | tag
    version_id: str
    max_ref_age_ms: int | None = None
    max_snapshot_age_ms: int | None = None
    min_snapshots_to_keep: int | None = None


# ------------------------------------------------------------------ files


class ColumnStats(_Base):
    field_id: int
    column: str | None = None
    value_count: int | None = None
    null_count: int | None = None
    nan_count: int | None = None
    size_bytes: int | None = None
    lower_bound: Any = None
    upper_bound: Any = None


class FileStatistics(_Base):
    record_count: int
    size_bytes: int
    columns: list[ColumnStats] = Field(default_factory=list)
    split_offsets: list[int] = Field(default_factory=list)
    sort_order_id: int | None = None


class FileRef(_Base):
    path: str
    file_type: FileType
    role: FileRole = FileRole.UNKNOWN
    size_bytes: int | None = None
    record_count: int | None = None
    file_format: str | None = None  # PARQUET / AVRO / ORC / PUFFIN / JSON
    content_type: str | None = None  # data / position deletes / equality deletes / deletion vector...
    status: EntryStatus | None = None
    partition: dict[str, Any] = Field(default_factory=dict)
    partition_spec_id: int | None = None
    snapshot_id: str | None = None  # snapshot that added the entry
    sequence_number: int | None = None
    file_sequence_number: int | None = None
    manifest_path: str | None = None
    statistics: FileStatistics | None = None
    referenced_data_file: str | None = None  # delete files / deletion vectors
    equality_ids: list[int] = Field(default_factory=list)
    content_offset: int | None = None
    content_size_in_bytes: int | None = None
    first_row_id: int | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class MetadataNode(_Base):
    """Node of the logical metadata tree (lazy-loaded)."""

    id: str
    label: str
    kind: str  # table, metadata, schemas, snapshot, manifest-list, manifest, data-file, ...
    path: str | None = None
    has_children: bool = False
    count: int | None = None
    badges: list[str] = Field(default_factory=list)
    attrs: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------ capabilities / table


class TableCapabilities(_Base):
    """Feature flags describing what the *table* uses and what the format plugin can show."""

    format: TableFormat
    format_version: int
    # what the table uses
    uses_position_deletes: bool = False
    uses_equality_deletes: bool = False
    uses_deletion_vectors: bool = False
    uses_row_lineage: bool = False
    uses_nested_types: bool = False
    uses_variant_type: bool = False
    uses_geo_types: bool = False
    uses_default_values: bool = False
    uses_unknown_type: bool = False
    uses_timestamp_nanos: bool = False
    partition_transforms: list[str] = Field(default_factory=list)
    has_partition_evolution: bool = False
    has_schema_evolution: bool = False
    has_branches_or_tags: bool = False
    has_statistics_files: bool = False
    has_encryption: bool = False
    # what the plugin can do (drives which UI sections are rendered)
    supports: list[str] = Field(default_factory=list)


class Table(_Base):
    ident: str  # catalog identifier or location
    name: str
    namespace: list[str] = Field(default_factory=list)
    format: TableFormat
    format_version: int
    table_uuid: str | None = None
    location: str
    metadata_location: str | None = None
    current_version_id: str | None = None
    current_schema_id: int | None = None
    current_spec_id: int | None = None
    default_sort_order_id: int | None = None
    last_updated_ms: int | None = None
    properties: dict[str, str] = Field(default_factory=dict)
    schemas: list[Schema] = Field(default_factory=list)
    partition_specs: list[PartitionSpec] = Field(default_factory=list)
    sort_orders: list[SortOrder] = Field(default_factory=list)
    refs: list[Ref] = Field(default_factory=list)
    version_count: int = 0
    capabilities: TableCapabilities | None = None
    catalog: str | None = None
    connection_id: int | None = None
    loaded_at_ms: int | None = None


# ------------------------------------------------------------------ infrastructure-facing


class StorageLocation(_Base):
    uri: str
    scheme: str
    bucket: str | None = None
    prefix: str = ""

    @classmethod
    def parse(cls, uri: str) -> StorageLocation:
        from otflens.storage.paths import split_uri

        scheme, bucket, key = split_uri(uri)
        return cls(uri=uri, scheme=scheme, bucket=bucket or None, prefix=key)


class Catalog(_Base):
    name: str
    type: str  # rest | glue | filesystem | path
    uri: str | None = None
    warehouse: str | None = None
    properties: dict[str, str] = Field(default_factory=dict)  # non-secret only


class ConnectionProfile(_Base):
    """Catalog and storage credentials are deliberately separate objects."""

    id: int | None = None
    name: str
    description: str | None = None
    is_demo: bool = False
    shared: bool = False
    owner: str | None = None
    catalog_type: str = "path"  # rest | glue | filesystem | path
    catalog_config: dict[str, Any] = Field(default_factory=dict)
    storage_type: str = "s3"  # s3 | minio | local
    storage_config: dict[str, Any] = Field(default_factory=dict)
    allowed_prefixes: list[str] = Field(default_factory=list)  # extra storage prefixes the profile may read

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) > 120:
            raise ValueError("name must be 1-120 characters")
        return v


class DiagnosticFinding(_Base):
    finding_id: str
    title: str
    severity: Severity
    status: FindingStatus
    category: str  # structural | layout | snapshot | statistics | specification | delete | teradata
    description: str
    affected_node: str | None = None
    evidence: list[str] = Field(default_factory=list)
    measured: dict[str, Any] = Field(default_factory=dict)
    why_it_matters: str | None = None
    impact: str | None = None
    recommendation: str | None = None
    affected_files: list[str] = Field(default_factory=list)
    affected_snapshots: list[str] = Field(default_factory=list)
    confidence: str = "high"
    applicable_formats: list[TableFormat] = Field(default_factory=list)


class Investigation(_Base):
    id: int | None = None
    name: str
    owner: str | None = None
    shared: bool = False
    table_ref: str
    snapshot_id: str | None = None
    selected_nodes: list[str] = Field(default_factory=list)
    filters: dict[str, Any] = Field(default_factory=dict)
    comparisons: list[dict[str, Any]] = Field(default_factory=list)
    diagnostics: dict[str, Any] | None = None
    notes: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None


class FieldChange(_Base):
    field_id: int
    change: str  # added | dropped | renamed | retyped | required_changed | doc_changed
    old_name: str | None = None
    new_name: str | None = None
    old_type: str | None = None
    new_type: str | None = None
    version_id: str | None = None
    timestamp_ms: int | None = None
    schema_id: int | None = None


class SnapshotDiff(_Base):
    from_id: str
    to_id: str
    summary_changes: dict[str, dict[str, str | None]] = Field(default_factory=dict)
    schema_changes: list[FieldChange] = Field(default_factory=list)
    spec_changed: bool = False
    sort_order_changed: bool = False
    property_changes: dict[str, dict[str, str | None]] = Field(default_factory=dict)
    ref_changes: list[dict[str, Any]] = Field(default_factory=list)
    added_files: list[FileRef] = Field(default_factory=list)
    removed_files: list[FileRef] = Field(default_factory=list)
    replaced_files: list[dict[str, Any]] = Field(default_factory=list)
    added_delete_files: list[FileRef] = Field(default_factory=list)
    removed_delete_files: list[FileRef] = Field(default_factory=list)
    record_delta: int = 0
    bytes_delta: int = 0
    totals: dict[str, Any] = Field(default_factory=dict)
    truncated: bool = False


def now_ms() -> int:
    return int(datetime.now(tz=UTC).timestamp() * 1000)
