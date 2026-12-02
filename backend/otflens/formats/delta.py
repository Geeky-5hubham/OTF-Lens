"""Delta Lake extension contract.

Demonstrates how Delta transaction-log metadata maps into the shared domain model (Version = commit, FileRef = add/remove
action, Schema/Field from the schema string). The plugin is registered as ``contract-only``: the API refuses to open
Delta tables for exploration until the remaining capabilities (statistics decoding, checkpoints, deletion vectors) exist.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from otflens.domain.models import (
    EntryStatus,
    Field_,
    FieldChange,
    FileRef,
    FileRole,
    FileType,
    MetadataNode,
    PartitionField,
    PartitionSpec,
    Schema,
    Table,
    TableCapabilities,
    TableFormat,
    Version,
)
from otflens.errors import MetadataError
from otflens.plugins.base import DetectionResult, FormatPlugin, TableHandle
from otflens.storage.base import AuthorizedStorage
from otflens.storage.paths import basename, join_uri


def _delta_type(t: Any) -> str:
    if isinstance(t, str):
        return t
    kind = t.get("type")
    if kind == "struct":
        return "struct<" + ", ".join(f"{f['name']}: {_delta_type(f['type'])}" for f in t["fields"]) + ">"
    if kind == "array":
        return f"array<{_delta_type(t['elementType'])}>"
    if kind == "map":
        return f"map<{_delta_type(t['keyType'])}, {_delta_type(t['valueType'])}>"
    return str(kind)


def _field(f: dict[str, Any], next_id: list[int]) -> Field_:
    md = f.get("metadata", {}) or {}
    fid = md.get("delta.columnMapping.id")
    if fid is None:  # no column mapping: Delta has no stable field ids, so ids are positional (documented limitation)
        fid = next_id[0]
        next_id[0] += 1
    children = [_field(c, next_id) for c in f["type"]["fields"]] if isinstance(f["type"], dict) and f["type"].get("type") == "struct" else []
    return Field_(id=int(fid), name=f["name"], type=_delta_type(f["type"]), required=not f.get("nullable", True), children=children)


class DeltaTableHandle(TableHandle):
    format = TableFormat.DELTA

    def __init__(self, location: str, commits: dict[int, list[dict[str, Any]]]):
        self.location = location
        self.commits = commits
        self.meta: dict[str, Any] = {}
        self.protocol: dict[str, Any] = {}
        self.live: dict[str, dict[str, Any]] = {}
        self.versions: list[Version] = []
        self._replay()

    def _replay(self) -> None:
        live: dict[str, dict[str, Any]] = {}
        for v in sorted(self.commits):
            actions = self.commits[v]
            added = removed = 0
            ts = 0
            op = None
            for a in actions:
                if "metaData" in a:
                    self.meta = a["metaData"]
                if "protocol" in a:
                    self.protocol = a["protocol"]
                if "commitInfo" in a:
                    ts = a["commitInfo"].get("timestamp", 0)
                    op = a["commitInfo"].get("operation")
                if "add" in a:
                    live[a["add"]["path"]] = {**a["add"], "_version": v}
                    added += 1
                if "remove" in a:
                    live.pop(a["remove"]["path"], None)
                    removed += 1
            self.versions.append(Version(version_id=str(v), parent_id=str(v - 1) if v > 0 else None, timestamp_ms=ts, operation=op, added_files=added,
                                         removed_files=removed, total_data_files=len(live), total_records=None, total_bytes=sum(x.get("size", 0) for x in live.values())))
        self.live = live

    def _schema(self) -> Schema:
        spec = json.loads(self.meta["schemaString"]) if self.meta.get("schemaString") else {"fields": []}
        counter = [1]
        return Schema(schema_id=0, fields=[_field(f, counter) for f in spec["fields"]])

    def table(self) -> Table:
        part = self.meta.get("partitionColumns", [])
        schema = self._schema()
        by_name = {f.name: f.id for f in schema.fields}
        spec = PartitionSpec(spec_id=0, fields=[PartitionField(source_id=by_name.get(c, -1), name=c, transform="identity") for c in part])
        last = self.versions[-1] if self.versions else None
        return Table(ident=self.location, name=basename(self.location), format=TableFormat.DELTA, format_version=int(self.protocol.get("minReaderVersion", 1)),
                     table_uuid=self.meta.get("id"), location=self.location, current_version_id=last.version_id if last else None, current_schema_id=0, current_spec_id=0,
                     last_updated_ms=last.timestamp_ms if last else None, properties={str(k): str(v) for k, v in (self.meta.get("configuration") or {}).items()},
                     schemas=[schema], partition_specs=[spec], version_count=len(self.versions), capabilities=self.capabilities())

    def capabilities(self) -> TableCapabilities:
        return TableCapabilities(format=TableFormat.DELTA, format_version=int(self.protocol.get("minReaderVersion", 1)),
                                 uses_deletion_vectors="deletionVectors" in (self.protocol.get("readerFeatures") or []),
                                 partition_transforms=["identity"] if self.meta.get("partitionColumns") else [], supports=["snapshots", "files", "schema_history"])

    def list_versions(self) -> list[Version]:
        return self.versions

    def schema_history(self) -> list[FieldChange]:
        return []  # contract: requires replaying successive metaData actions

    def list_files(self, version_id: str | None = None) -> Iterator[FileRef]:
        upto = int(version_id) if version_id is not None else None
        files: dict[str, dict[str, Any]] = {}
        for v in sorted(self.commits):
            if upto is not None and v > upto:
                break
            for a in self.commits[v]:
                if "add" in a:
                    files[a["add"]["path"]] = {**a["add"], "_version": v}
                if "remove" in a:
                    files.pop(a["remove"]["path"], None)
        for p, a in files.items():
            stats = json.loads(a["stats"]) if a.get("stats") else {}
            yield FileRef(path=join_uri(self.location, p), file_type=FileType.DATA, role=FileRole.LIVE, size_bytes=a.get("size"), record_count=stats.get("numRecords"),
                          file_format="PARQUET", content_type="data", status=EntryStatus.ADDED, partition=a.get("partitionValues") or {}, snapshot_id=str(a["_version"]))

    def logical_tree(self, node_id: str | None = None, *, offset: int = 0, limit: int = 200) -> list[MetadataNode]:
        if node_id in (None, "root"):
            return [MetadataNode(id="_delta_log", label="_delta_log", kind="log", has_children=bool(self.commits), count=len(self.commits))]
        return [MetadataNode(id=f"commit:{v}", label=f"{v:020d}.json", kind="commit", count=len(a)) for v, a in sorted(self.commits.items())][offset: offset + limit]

    def classify_path(self, path: str) -> FileType:
        n = basename(path)
        if n.endswith(".json") and "_delta_log" in path:
            return FileType.METADATA
        return FileType.DATA if n.endswith(".parquet") else FileType.OTHER

    def raw_metadata(self) -> dict[str, Any]:
        return {"metaData": self.meta, "protocol": self.protocol}


class DeltaPlugin(FormatPlugin):
    format = TableFormat.DELTA
    display_name = "Delta Lake"
    status = "contract-only"

    def detect(self, storage: AuthorizedStorage, location: str) -> DetectionResult | None:
        log = join_uri(location, "_delta_log")
        try:
            first = next(iter(storage.list(log, recursive=False)), None)
        except Exception:  # noqa: BLE001 - not a Delta table or not listable
            return None
        return DetectionResult(TableFormat.DELTA, location=location.rstrip("/")) if first else None

    def load_table(self, storage, location, *, metadata_location=None, ident=None) -> DeltaTableHandle:
        log = join_uri(location, "_delta_log")
        commits: dict[int, list[dict[str, Any]]] = {}
        for obj in storage.list(log, recursive=False):
            n = basename(obj.path)
            if n.endswith(".json") and n[:20].isdigit():
                commits[int(n[:20])] = [json.loads(line) for line in storage.read_all(obj.path).decode().splitlines() if line.strip()]
        if not commits:
            raise MetadataError(f"No Delta commits found under {log}")
        return DeltaTableHandle(location.rstrip("/"), commits)
