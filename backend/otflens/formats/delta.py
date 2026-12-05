"""Delta Lake format plugin: transaction-log reader (JSON commits and classic Parquet checkpoints), table state
reconstruction and mapping into the shared domain model.

Scope and limits (all reported, never silently ignored):
* reader protocol versions up to 3 with the ``deletionVectors``, ``columnMapping``, ``timestampNtz``, ``typeWidening``,
  ``variantType`` and ``vacuumProtocolCheck`` features; v2 checkpoints and catalog-managed commits are rejected;
* history older than the checkpoint used to start the replay is unavailable (``history_complete`` is False);
* checkpoint statistics are read from the JSON ``stats`` column only (not ``stats_parsed``).
"""

from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

import pyarrow as pa
import pyarrow.parquet as pq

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
from otflens.errors import MalformedFile, MetadataError, UnsupportedFeature
from otflens.plugins.base import DetectionResult, FormatPlugin, TableHandle
from otflens.readers.delta_dv import DecodedDeletionVector, DeletionVectorDescriptor, read_deletion_vector
from otflens.storage.base import AuthorizedStorage
from otflens.storage.paths import basename, join_uri, normalize_uri

_COMMIT_FILE = re.compile(r"^([0-9]{20})\.json$")
_CHECKPOINT_SINGLE = re.compile(r"^([0-9]{20})\.checkpoint\.parquet$")
_CHECKPOINT_PART = re.compile(r"^([0-9]{20})\.checkpoint\.([0-9]{10})\.([0-9]{10})\.parquet$")
_CHECKPOINT_V2 = re.compile(r"^([0-9]{20})\.checkpoint\.[^.]+\.(json|parquet)$")

MAX_CHECKPOINT_ACTIONS = 2_000_000
MAX_FULL_HISTORY_COMMITS = 2000
SUPPORTED_READER_FEATURES = {"deletionVectors", "columnMapping", "timestampNtz", "typeWidening", "typeWidening-preview", "variantType",
                             "variantType-preview", "vacuumProtocolCheck"}
MAX_READER_VERSION = 3
COLUMN_MAPPING_MODE = "delta.columnMapping.mode"
PHYSICAL_NAME_KEY = "delta.columnMapping.physicalName"
ID_KEY = "delta.columnMapping.id"
_CHECKPOINT_COLUMNS = ("protocol", "metaData", "add", "remove", "sidecar", "checkpointMetadata")


# ----------------------------------------------------------------------------- schema mapping
def _delta_type(t: Any) -> str:
    if isinstance(t, str):
        return t
    if not isinstance(t, dict):
        return str(t)
    kind = t.get("type")
    if kind == "struct":
        return "struct<" + ", ".join(f"{f.get('name')}: {_delta_type(f.get('type'))}" for f in t.get("fields", [])) + ">"
    if kind == "array":
        return f"array<{_delta_type(t.get('elementType'))}>"
    if kind == "map":
        return f"map<{_delta_type(t.get('keyType'))}, {_delta_type(t.get('valueType'))}>"
    return str(kind)


def _field(f: dict[str, Any], next_id: list[int]) -> Field_:
    md = f.get("metadata") or {}
    fid = md.get(ID_KEY)
    if fid is None:  # no column mapping: Delta has no stable field ids, so ids are positional (documented limitation)
        fid = next_id[0]
        next_id[0] += 1
    ftype = f.get("type")
    children = [_field(c, next_id) for c in ftype["fields"]] if isinstance(ftype, dict) and ftype.get("type") == "struct" else []
    comment = md.get("comment")
    return Field_(id=int(fid), name=str(f.get("name")), type=_delta_type(ftype), required=not f.get("nullable", True), doc=comment if isinstance(comment, str) else None,
                  children=children)


def parse_schema(schema_string: str, schema_id: int) -> tuple[Schema, dict[str, Any]]:
    try:
        spec = json.loads(schema_string)
    except json.JSONDecodeError as exc:
        raise MetadataError("Delta metaData has an invalid schemaString") from exc
    if not isinstance(spec, dict) or not isinstance(spec.get("fields"), list):
        raise MetadataError("Delta schemaString is not a struct type")
    counter = [1]
    return Schema(schema_id=schema_id, fields=[_field(f, counter) for f in spec["fields"]]), spec


# ----------------------------------------------------------------------------- file model
@dataclass
class DeltaFile:
    path: str
    uri: str
    size: int | None
    partition: dict[str, str | None]
    modification_time: int | None
    data_change: bool
    stats: dict[str, Any] | None
    stats_invalid: bool
    num_records: int | None
    dv: DeletionVectorDescriptor | None
    version: int  # version of the latest add (or remove) action for this path
    deletion_timestamp: int | None = None
    external: bool = False
    tags: dict[str, Any] = field(default_factory=dict)
    dv_error: str | None = None  # a deletion vector descriptor that could not be interpreted; reported by diagnostics
    first_version: int | None = None  # version in which the file entered the table; kept across in-place rewrites such as deletion vector updates

    def __post_init__(self) -> None:
        if self.first_version is None:
            self.first_version = self.version

    @property
    def logical_records(self) -> int | None:
        if self.num_records is None:
            return None
        return max(self.num_records - (self.dv.cardinality if self.dv else 0), 0)

    @property
    def deleted_ratio(self) -> float | None:
        if self.dv is None or not self.num_records:
            return None
        return min(self.dv.cardinality / self.num_records, 1.0)

    def to_dict(self, *, with_stats: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "path": self.path, "uri": self.uri, "size_bytes": self.size, "partition": self.partition, "modification_time_ms": self.modification_time,
            "data_change": self.data_change, "num_records": self.num_records, "logical_records": self.logical_records,
            "version_added": self.first_version, "version_changed": self.version, "has_deletion_vector": self.dv is not None, "deleted_rows": self.dv.cardinality if self.dv else 0,
            "deleted_ratio": self.deleted_ratio, "has_stats": self.stats is not None, "external": self.external, "deletion_vector_error": self.dv_error,
        }
        if self.deletion_timestamp is not None:
            out["deletion_timestamp_ms"] = self.deletion_timestamp
        if self.dv is not None:
            out["deletion_vector"] = self.dv.to_dict()
        if with_stats:
            out["stats"] = self.stats
        return out


def _file_from_action(table_root: str, raw: dict[str, Any], version: int) -> DeltaFile:
    path = raw.get("path")
    if not isinstance(path, str) or not path:
        raise MetadataError(f"Invalid file path in Delta log at version {version}")
    decoded = unquote(path)
    uri = normalize_uri(decoded) if "://" in decoded else (decoded if decoded.startswith("/") else join_uri(table_root, decoded))
    root = table_root.rstrip("/")
    external = not (uri == root or uri.startswith(root + "/"))
    partition = raw.get("partitionValues") or {}
    if not isinstance(partition, dict):
        raise MetadataError(f"Invalid partitionValues for {path}")
    stats: dict[str, Any] | None = None
    invalid = False
    if isinstance(raw.get("stats"), str) and raw["stats"]:
        try:
            parsed = json.loads(raw["stats"])
            stats = parsed if isinstance(parsed, dict) else None
            invalid = stats is None
        except json.JSONDecodeError:
            invalid = True
    num = stats.get("numRecords") if stats else None
    dv: DeletionVectorDescriptor | None = None
    dv_error: str | None = None
    if raw.get("deletionVector"):
        try:
            dv = DeletionVectorDescriptor.from_action(raw["deletionVector"])
        except (MalformedFile, UnsupportedFeature) as exc:
            dv_error = exc.message
    size = raw.get("size")
    tags = raw.get("tags")
    return DeltaFile(
        path=path, uri=uri, size=size if type(size) is int else None, partition={str(k): (None if v is None else str(v)) for k, v in partition.items()},
        modification_time=raw.get("modificationTime") if type(raw.get("modificationTime")) is int else None, data_change=bool(raw.get("dataChange", True)),
        stats=stats, stats_invalid=invalid, num_records=num if type(num) is int else None, dv=dv, version=version,
        deletion_timestamp=raw.get("deletionTimestamp") if type(raw.get("deletionTimestamp")) is int else None, external=external,
        tags=tags if isinstance(tags, dict) else {}, dv_error=dv_error,
    )


def _ordered_file_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reconcile a remove of an old DV before an add of its replacement, independent of JSON order."""
    positions: dict[str, list[int]] = {}
    for i, action in enumerate(actions):
        body = action.get("add") or action.get("remove")
        if isinstance(body, dict) and isinstance(body.get("path"), str):
            positions.setdefault(body["path"], []).append(i)
    ordered = list(actions)
    for indexes in positions.values():
        adds = [actions[i] for i in indexes if "add" in actions[i]]
        removes = [actions[i] for i in indexes if "remove" in actions[i]]
        if len(adds) != 1 or len(removes) != 1:
            continue
        add_dv = adds[0]["add"].get("deletionVector") or {}
        remove_dv = removes[0]["remove"].get("deletionVector") or {}
        if not isinstance(add_dv, dict) or not isinstance(remove_dv, dict):
            continue
        def identity(dv: dict[str, Any]) -> tuple[Any, Any, Any]:
            return dv.get("storageType"), dv.get("pathOrInlineDv"), dv.get("offset")
        if identity(add_dv) != identity(remove_dv):
            ordered[indexes[0]], ordered[indexes[1]] = removes[0], adds[0]
    return ordered


@dataclass
class _Totals:
    files: int = 0
    bytes: int = 0
    records: int = 0
    files_without_records: int = 0
    dv_files: int = 0
    dv_rows: int = 0

    def add(self, f: DeltaFile, sign: int = 1) -> None:
        self.files += sign
        self.bytes += sign * (f.size or 0)
        if f.logical_records is None:
            self.files_without_records += sign
        else:
            self.records += sign * f.logical_records
        if f.dv is not None:
            self.dv_files += sign
            self.dv_rows += sign * f.dv.cardinality


def _scalar_summary(commit_info: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k in ("engineInfo", "userName", "userId", "clientVersion", "isolationLevel", "isBlindAppend", "readVersion", "txnId"):
        v = commit_info.get(k)
        if v is not None and not isinstance(v, dict | list):
            out[k] = str(v)[:300]
    for prefix, key in (("param.", "operationParameters"), ("metric.", "operationMetrics")):
        block = commit_info.get(key)
        if isinstance(block, dict):
            for k, v in list(block.items())[:30]:
                out[prefix + str(k)] = str(v)[:300]
    return out


# ----------------------------------------------------------------------------- table handle
class DeltaTableHandle(TableHandle):
    format = TableFormat.DELTA

    def __init__(self, location: str, commits: dict[int, list[dict[str, Any]]], *, checkpoint_version: int | None = None,
                 commit_times: dict[int, int] | None = None, storage: AuthorizedStorage | None = None, ident: str | None = None,
                 history_complete: bool = True, history_note: str | None = None):
        self.location = location
        self.ident = ident or location
        self.commits = commits
        self.checkpoint_version = checkpoint_version
        self.commit_times = commit_times or {}
        self.storage = storage
        self.history_complete = history_complete
        self.history_note = history_note
        self.checkpoint_versions: list[int] = []
        self._inverse_columns: dict[str, str] | None = None
        self.meta: dict[str, Any] = {}
        self.protocol: dict[str, Any] = {}
        self.schemas: list[Schema] = []
        self.schema_specs: list[dict[str, Any]] = []
        self.partition_columns: list[list[str]] = []
        self.schema_versions: list[int] = []
        self.config_history: list[tuple[int, dict[str, str]]] = []
        self.protocol_history: list[tuple[int, dict[str, Any]]] = []
        self.versions: list[Version] = []
        self.commit_info: dict[int, dict[str, Any]] = {}
        self.live: dict[str, DeltaFile] = {}
        self.tombstones: dict[str, DeltaFile] = {}
        self.totals = _Totals()
        self.loaded_at_ms = int(__import__("time").time() * 1000)
        self._lock = threading.RLock()
        self._state_cache: OrderedDict[int, tuple[dict[str, DeltaFile], dict[str, DeltaFile]]] = OrderedDict()
        self._replay()

    # --------------------------------------------------------------- replay
    def _on_metadata(self, version: int, meta: dict[str, Any]) -> None:
        schema_string = meta.get("schemaString")
        if not isinstance(schema_string, str) or not schema_string:
            raise MetadataError(f"Delta metaData at version {version} has no schemaString")
        parts = meta.get("partitionColumns") or []
        if not isinstance(parts, list):
            raise MetadataError("Delta partitionColumns must be a list")
        self.meta = meta
        self.config_history.append((version, {str(k): str(v) for k, v in (meta.get("configuration") or {}).items()}))
        if not self.schemas or self.schema_specs[-1] != json.loads(schema_string) or self.partition_columns[-1] != parts:
            schema, spec = parse_schema(schema_string, len(self.schemas))
            self.schemas.append(schema)
            self.schema_specs.append(spec)
            self.partition_columns.append([str(p) for p in parts])
            self.schema_versions.append(version)

    def _apply(self, live: dict[str, DeltaFile], tomb: dict[str, DeltaFile], totals: _Totals | None, version: int, actions: list[dict[str, Any]],
               is_checkpoint: bool) -> tuple[int, int, int, int, int]:
        added = removed = added_bytes = removed_bytes = added_records = 0
        just_removed: dict[str, int | None] = {}  # a remove followed by an add of the same path in one commit is an in-place rewrite
        for a in _ordered_file_actions(actions):
            if "add" in a:
                f = _file_from_action(self.location, a["add"], version)
                old = live.get(f.path)
                if old is not None and totals is not None:
                    totals.add(old, -1)
                f.first_version = old.first_version if old is not None else just_removed.pop(f.path, version)
                live[f.path] = f
                tomb.pop(f.path, None)
                if totals is not None:
                    totals.add(f)
                if not is_checkpoint:
                    added += 1
                    added_bytes += f.size or 0
                    added_records += f.logical_records or 0
            if "remove" in a:
                r = _file_from_action(self.location, a["remove"], version)
                old = live.pop(r.path, None)
                if old is not None and totals is not None:
                    totals.add(old, -1)
                if old is not None:
                    just_removed[r.path] = old.first_version
                    r.first_version = old.first_version
                if not is_checkpoint or r.path not in live:
                    tomb[r.path] = r
                if not is_checkpoint:
                    removed += 1
                    removed_bytes += (old.size if old and old.size is not None else r.size) or 0
        return added, removed, added_bytes, removed_bytes, added_records

    def _replay(self) -> None:
        live: dict[str, DeltaFile] = {}
        tomb: dict[str, DeltaFile] = {}
        totals = _Totals()
        ordered = sorted(self.commits)
        for v in ordered:
            actions = self.commits[v]
            is_cp = v == self.checkpoint_version
            commit_info: dict[str, Any] = {}
            schema_changed = protocol_changed = False
            for a in actions:
                if isinstance(a.get("protocol"), dict):
                    self.protocol = a["protocol"]
                    self.protocol_history.append((v, a["protocol"]))
                    protocol_changed = True
                if isinstance(a.get("metaData"), dict):
                    before = len(self.schemas)
                    self._on_metadata(v, a["metaData"])
                    schema_changed = len(self.schemas) != before and not is_cp and before > 0
                if isinstance(a.get("commitInfo"), dict):
                    commit_info = a["commitInfo"]
            self.commit_info[v] = commit_info
            added, removed, added_bytes, removed_bytes, added_records = self._apply(live, tomb, totals, v, actions, is_cp)
            ts = commit_info.get("timestamp")
            ts = ts if type(ts) is int else self.commit_times.get(v, 0)
            summary = _scalar_summary(commit_info)
            if schema_changed:
                summary["schema_changed"] = "true"
            if protocol_changed and not is_cp and v != ordered[0]:
                summary["protocol_changed"] = "true"
            if is_cp:
                summary["checkpoint"] = "true"
            op = commit_info.get("operation")
            self.versions.append(Version(
                version_id=str(v), parent_id=None if (v == ordered[0]) else str(v - 1), timestamp_ms=ts, operation=op if isinstance(op, str) else ("CHECKPOINT" if is_cp else None),
                summary=summary, schema_id=len(self.schemas) - 1, added_files=None if is_cp else added, removed_files=None if is_cp else removed,
                added_records=None if is_cp else added_records,
                total_data_files=totals.files, total_bytes=totals.bytes, total_records=totals.records if totals.files_without_records == 0 else None,
                total_delete_files=totals.dv_files,
            ))
        self.live, self.tombstones, self.totals = live, tomb, totals
        self._state_cache[ordered[-1]] = (live, tomb)

    # --------------------------------------------------------------- state access
    @property
    def first_version(self) -> int:
        return min(self.commits)

    @property
    def latest_version(self) -> int:
        return max(self.commits)

    def has_version(self, version: int) -> bool:
        return version in self.commits

    def resolve_version(self, version_id: str | int | None) -> int:
        if version_id is None or version_id == "":
            return self.latest_version
        try:
            v = int(version_id)
        except (TypeError, ValueError) as exc:
            raise MetadataError(f"Invalid Delta version '{version_id}'") from exc
        if not self.has_version(v):
            hint = "History before the checkpoint used to open this table is not available." if not self.history_complete else None
            raise MetadataError(f"Delta version {v} is not available in the loaded log", hint=hint)
        return v

    def state_at(self, version: int) -> tuple[dict[str, DeltaFile], dict[str, DeltaFile]]:
        """(active files, tombstones) after ``version``; computed by replay and cached for a few versions."""
        with self._lock:
            cached = self._state_cache.get(version)
            if cached is not None:
                self._state_cache.move_to_end(version)
                return cached
        live: dict[str, DeltaFile] = {}
        tomb: dict[str, DeltaFile] = {}
        for v in sorted(self.commits):
            if v > version:
                break
            self._apply(live, tomb, None, v, self.commits[v], v == self.checkpoint_version)
        with self._lock:
            self._state_cache[version] = (live, tomb)
            while len(self._state_cache) > 6:
                self._state_cache.popitem(last=False)
        return live, tomb

    def files_at(self, version: str | int | None = None) -> dict[str, DeltaFile]:
        return self.state_at(self.resolve_version(version))[0]

    def changes_in(self, version: int) -> tuple[list[DeltaFile], list[DeltaFile]]:
        """Files added and removed by a single commit (empty for the checkpoint baseline)."""
        v = self.resolve_version(version)
        if v == self.checkpoint_version:
            return [], []
        adds, removes = [], []
        for a in self.commits[v]:
            if "add" in a:
                adds.append(_file_from_action(self.location, a["add"], v))
            if "remove" in a:
                removes.append(_file_from_action(self.location, a["remove"], v))
        return adds, removes

    def schema_at(self, version: int) -> Schema:
        idx = max((i for i, v in enumerate(self.schema_versions) if v <= version), default=0)
        return self.schemas[idx]

    def partition_columns_at(self, version: int) -> list[str]:
        idx = max((i for i, v in enumerate(self.schema_versions) if v <= version), default=0)
        return self.partition_columns[idx]

    def config_at(self, version: int) -> dict[str, str]:
        out: dict[str, str] = {}
        for v, cfg in self.config_history:
            if v <= version:
                out = cfg
        return out

    def protocol_at(self, version: int) -> dict[str, Any]:
        out = self.protocol_history[0][1] if self.protocol_history else self.protocol
        for v, p in self.protocol_history:
            if v <= version:
                out = p
        return out

    def logical_partition(self, f: DeltaFile) -> dict[str, str | None]:
        """Partition values keyed by logical column name (the log uses physical names when column mapping is on)."""
        if self._inverse_columns is None:
            self._inverse_columns = {phys: logical for logical, phys in self.physical_columns().items()}
        inverse = self._inverse_columns
        return {inverse.get(k, k): v for k, v in f.partition.items()}

    def lifecycle(self) -> dict[str, list[tuple[int, int | None]]]:
        """For every path: intervals [first version containing it, version that removed it or None). Used by the vacuum planner."""
        out: dict[str, list[list[int | None]]] = {}
        for v in sorted(self.commits):
            is_cp = v == self.checkpoint_version
            actions = _ordered_file_actions(self.commits[v])
            last_action: dict[str, str] = {}
            for a in actions:
                for kind in ("add", "remove"):
                    if kind in a:
                        last_action[a[kind]["path"]] = kind
            for a in actions:
                if "add" in a:
                    path = a["add"]["path"]
                    spans = out.setdefault(path, [])
                    if not spans or spans[-1][1] is not None:
                        spans.append([v, None])
                if "remove" in a and not is_cp and last_action.get(a["remove"]["path"]) != "add":
                    open_span = out.get(a["remove"]["path"])
                    if open_span and open_span[-1][1] is None:
                        open_span[-1][1] = v
        return {p: [(s, e) for s, e in spans] for p, spans in out.items()}  # type: ignore[misc]

    def column_mapping_mode(self) -> str:
        return self.config_at(self.latest_version).get(COLUMN_MAPPING_MODE, "none")

    def physical_columns(self, version: int | None = None) -> dict[str, str]:
        """logical dotted path -> physical dotted path (identity unless column mapping is on)."""
        idx = len(self.schemas) - 1 if version is None else max((i for i, v in enumerate(self.schema_versions) if v <= version), default=0)
        out: dict[str, str] = {}

        def walk(fields: list[dict[str, Any]], logical: str, physical: str) -> None:
            for f in fields:
                name = str(f.get("name"))
                phys = (f.get("metadata") or {}).get(PHYSICAL_NAME_KEY) or name
                lp, pp = f"{logical}{name}", f"{physical}{phys}"
                out[lp] = pp
                t = f.get("type")
                if isinstance(t, dict) and t.get("type") == "struct":
                    walk(t.get("fields", []), lp + ".", pp + ".")

        walk(self.schema_specs[idx].get("fields", []), "", "")
        return out

    # --------------------------------------------------------------- deletion vectors
    def read_dv(self, f: DeltaFile) -> DecodedDeletionVector:
        if f.dv is None:
            raise MalformedFile("File has no deletion vector")
        return read_deletion_vector(f.dv, self.location, self.storage)

    # --------------------------------------------------------------- TableHandle API
    def table(self) -> Table:
        last = self.versions[-1]
        specs = []
        for i, cols in enumerate(self.partition_columns):
            ids = {f.name: f.id for f in self.schemas[i].fields}
            specs.append(PartitionSpec(spec_id=i, fields=[PartitionField(source_id=ids.get(c, -1), name=c, transform="identity") for c in cols]))
        ns = [] if "/" in self.ident or "://" in self.ident else self.ident.split(".")[:-1]
        name = basename(self.location) if "/" in self.ident or "://" in self.ident else self.ident.rsplit(".", 1)[-1]
        return Table(
            ident=self.ident, name=name, namespace=ns, format=TableFormat.DELTA, format_version=int(self.protocol.get("minReaderVersion", 1) or 1),
            table_uuid=self.meta.get("id"), location=self.location, metadata_location=join_uri(self.location, "_delta_log", f"{self.latest_version:020d}.json"),
            current_version_id=last.version_id, current_schema_id=len(self.schemas) - 1, current_spec_id=len(specs) - 1, last_updated_ms=last.timestamp_ms or None,
            properties={str(k): str(v) for k, v in (self.meta.get("configuration") or {}).items()}, schemas=self.schemas, partition_specs=specs,
            version_count=len(self.versions), capabilities=self.capabilities(), loaded_at_ms=self.loaded_at_ms,
        )

    def capabilities(self) -> TableCapabilities:
        features = set(self.protocol.get("readerFeatures") or []) | set(self.protocol.get("writerFeatures") or [])
        return TableCapabilities(
            format=TableFormat.DELTA, format_version=int(self.protocol.get("minReaderVersion", 1) or 1),
            uses_deletion_vectors="deletionVectors" in features or self.totals.dv_files > 0,
            uses_nested_types=any(f.children for s in self.schemas[-1:] for f in s.fields),
            partition_transforms=["identity"] if self.partition_columns[-1] else [],
            has_partition_evolution=len({tuple(p) for p in self.partition_columns}) > 1, has_schema_evolution=len(self.schemas) > 1,
            supports=["delta_explorer", "diagnostics"],
        )

    def list_versions(self) -> list[Version]:
        return self.versions

    def schema_history(self) -> list[FieldChange]:
        by_id = self.column_mapping_mode() != "none"
        out: list[FieldChange] = []
        for i in range(1, len(self.schemas)):
            version = self.schema_versions[i]
            ts = next((v.timestamp_ms for v in self.versions if v.version_id == str(version)), None)
            out.extend(diff_schemas(self.schemas[i - 1], self.schemas[i], by_id=by_id, version_id=str(version), timestamp_ms=ts, schema_id=i))
        return out

    def list_files(self, version_id: str | None = None) -> Iterator[FileRef]:
        for f in self.files_at(version_id).values():
            yield FileRef(
                path=f.uri, file_type=FileType.DATA, role=FileRole.LIVE, size_bytes=f.size, record_count=f.num_records, file_format="PARQUET", content_type="data",
                status=EntryStatus.EXISTING, partition=dict(f.partition), snapshot_id=str(f.version),
                extra={"deleted_rows": f.dv.cardinality if f.dv else 0, "deletion_vector": f.dv.to_dict() if f.dv else None},
            )

    def logical_tree(self, node_id: str | None = None, *, offset: int = 0, limit: int = 200) -> list[MetadataNode]:
        if node_id in (None, "root"):
            return [MetadataNode(id="_delta_log", label="_delta_log", kind="log", has_children=bool(self.commits), count=len(self.commits))]
        return [MetadataNode(id=f"commit:{v}", label=f"{v:020d}.checkpoint.parquet" if v == self.checkpoint_version else f"{v:020d}.json",
                             kind="checkpoint" if v == self.checkpoint_version else "commit", count=len(a))
                for v, a in sorted(self.commits.items())][offset: offset + limit]

    def classify_path(self, path: str) -> FileType:
        n = basename(path)
        if "_delta_log" in path:
            return FileType.METADATA
        if n.startswith("deletion_vector_") and n.endswith(".bin"):
            return FileType.DELETION_VECTOR
        return FileType.DATA if n.endswith(".parquet") else FileType.OTHER

    def raw_metadata(self) -> dict[str, Any]:
        return {"metaData": self.meta, "protocol": self.protocol, "checkpoint_version": self.checkpoint_version, "history_complete": self.history_complete}


def diff_schemas(old: Schema, new: Schema, *, by_id: bool, version_id: str | None = None, timestamp_ms: int | None = None,
                 schema_id: int | None = None) -> list[FieldChange]:
    """Field changes between two schemas, matched by column-mapping id when available, else by dotted name."""
    def key(fid: int, path: str) -> Any:
        return fid if by_id else path

    a = {key(fid, p): (fid, p, f) for fid, (p, f) in old.flat().items()}
    b = {key(fid, p): (fid, p, f) for fid, (p, f) in new.flat().items()}
    changes: list[FieldChange] = []
    common: dict[str, Any] = {"version_id": version_id, "timestamp_ms": timestamp_ms, "schema_id": schema_id}
    for k, (fid, path, f) in b.items():
        if k not in a:
            changes.append(FieldChange(field_id=fid, change="added", new_name=path, new_type=f.type, **common))
            continue
        ofid, opath, of = a[k]
        if opath != path:
            changes.append(FieldChange(field_id=fid, change="renamed", old_name=opath, new_name=path, **common))
        if of.type != f.type and not (of.children and f.children):
            changes.append(FieldChange(field_id=fid, change="retyped", new_name=path, old_type=of.type, new_type=f.type, **common))
        if of.required != f.required:
            changes.append(FieldChange(field_id=fid, change="required_changed", new_name=path, old_type=str(of.required), new_type=str(f.required), **common))
        if (of.doc or None) != (f.doc or None):
            changes.append(FieldChange(field_id=fid, change="doc_changed", new_name=path, **common))
    for k, (fid, path, f) in a.items():
        if k not in b:
            changes.append(FieldChange(field_id=fid, change="dropped", old_name=path, old_type=f.type, **common))
    return changes


# ----------------------------------------------------------------------------- log reading
@dataclass
class _LogListing:
    commits: dict[int, tuple[str, int | None]] = field(default_factory=dict)
    checkpoints: dict[int, list[tuple[int, int, str, int | None]]] = field(default_factory=dict)  # version -> [(part, parts, path, mtime)]
    v2_checkpoints: set[int] = field(default_factory=set)


def list_log(storage: AuthorizedStorage, location: str) -> _LogListing:
    listing = _LogListing()
    for obj in storage.list(join_uri(location, "_delta_log"), recursive=False):
        name = basename(obj.path)
        if m := _COMMIT_FILE.fullmatch(name):
            listing.commits[int(m.group(1))] = (obj.path, obj.mtime_ms)
        elif m := _CHECKPOINT_SINGLE.fullmatch(name):
            listing.checkpoints.setdefault(int(m.group(1)), []).append((1, 1, obj.path, obj.mtime_ms))
        elif m := _CHECKPOINT_PART.fullmatch(name):
            listing.checkpoints.setdefault(int(m.group(1)), []).append((int(m.group(2)), int(m.group(3)), obj.path, obj.mtime_ms))
        elif m := _CHECKPOINT_V2.fullmatch(name):
            listing.v2_checkpoints.add(int(m.group(1)))
    return listing


_CRC_FILE = re.compile(r"^([0-9]{20})\.crc$")
_COMPACTED_FILE = re.compile(r"^([0-9]{20})\.([0-9]{20})\.compacted\.json$")


def classify_log_file(rel: str) -> dict[str, Any]:
    """Kind and version of an object under ``_delta_log`` (``rel`` is the path relative to that directory)."""
    name = rel.rsplit("/", 1)[-1]
    top = rel.split("/", 1)[0] if "/" in rel else ""
    out: dict[str, Any] = {"kind": "other", "version": None, "end_version": None, "part": None, "parts": None, "format": "unknown"}
    if top == "_sidecars":
        out.update(kind="sidecar", format="parquet" if name.endswith(".parquet") else "unknown")
    elif top == "_commits":
        m = re.match(r"^([0-9]{20})\.", name)
        out.update(kind="staged_commit", version=int(m.group(1)) if m else None, format="json" if name.endswith(".json") else "unknown")
    elif m := _COMMIT_FILE.fullmatch(name):
        out.update(kind="commit", version=int(m.group(1)), format="json")
    elif m := _CHECKPOINT_SINGLE.fullmatch(name):
        out.update(kind="checkpoint", version=int(m.group(1)), part=1, parts=1, format="parquet")
    elif m := _CHECKPOINT_PART.fullmatch(name):
        out.update(kind="checkpoint", version=int(m.group(1)), part=int(m.group(2)), parts=int(m.group(3)), format="parquet")
    elif m := _CHECKPOINT_V2.fullmatch(name):
        out.update(kind="checkpoint_v2", version=int(m.group(1)), format=m.group(2))
    elif m := _COMPACTED_FILE.fullmatch(name):
        out.update(kind="compacted", version=int(m.group(1)), end_version=int(m.group(2)), format="json")
    elif m := _CRC_FILE.fullmatch(name):
        out.update(kind="crc", version=int(m.group(1)), format="json")
    elif name == "_last_checkpoint":
        out.update(kind="last_checkpoint", format="json")
    return out


def latest_version(storage: AuthorizedStorage, location: str) -> int | None:
    listing = list_log(storage, location)
    candidates = list(listing.commits) + list(listing.checkpoints)
    return max(candidates) if candidates else None


def _complete_checkpoint(parts: list[tuple[int, int, str, int | None]]) -> list[str] | None:
    """Paths of a complete checkpoint (single file or every part), else None."""
    singles = [p for p in parts if p[1] == 1 and p[0] == 1]
    if singles:
        return [singles[0][2]]
    by_total: dict[int, dict[int, str]] = {}
    for part, total, path, _ in parts:
        by_total.setdefault(total, {})[part] = path
    for total, found in sorted(by_total.items(), reverse=True):
        if total <= 1000 and set(found) == set(range(1, total + 1)):
            return [found[i] for i in range(1, total + 1)]
    return None


def _read_commit(storage: AuthorizedStorage, path: str) -> list[dict[str, Any]]:
    try:
        lines = storage.read_all(path).decode("utf-8").splitlines()
        actions = [json.loads(line) for line in lines if line.strip()]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MetadataError(f"Malformed Delta commit: {path}") from exc
    if not all(isinstance(action, dict) for action in actions):
        raise MetadataError(f"Delta commit contains a non-object action: {path}")
    return actions


def _read_checkpoint(storage: AuthorizedStorage, paths: list[str]) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for path in paths:
        try:
            parquet = pq.ParquetFile(pa.BufferReader(storage.read_all(path)))
            columns = [c for c in _CHECKPOINT_COLUMNS if c in parquet.schema_arrow.names]
            for batch in parquet.iter_batches(batch_size=4096, columns=columns):
                for row in batch.to_pylist():
                    if row.get("sidecar") is not None or row.get("checkpointMetadata") is not None:
                        raise UnsupportedFeature("Delta v2 checkpoints (sidecars) are not supported")
                    for kind in ("protocol", "metaData", "add", "remove"):
                        value = row.get(kind)
                        if value is None:
                            continue
                        if not isinstance(value, dict):
                            raise MetadataError(f"Invalid {kind} action in Delta checkpoint")
                        for map_name in ("configuration", "partitionValues", "tags"):
                            if isinstance(value.get(map_name), list):
                                try:
                                    value[map_name] = dict(value[map_name])
                                except (TypeError, ValueError) as exc:
                                    raise MetadataError(f"Invalid {map_name} map in Delta checkpoint") from exc
                        actions.append({kind: value})
                        if len(actions) > MAX_CHECKPOINT_ACTIONS:
                            raise UnsupportedFeature("Delta checkpoint exceeds the supported action limit")
        except (pa.ArrowException, OSError) as exc:
            raise MetadataError(f"Malformed Delta checkpoint: {path}") from exc
    return actions


def validate_protocol(protocol: dict[str, Any]) -> None:
    reader = protocol.get("minReaderVersion", 1)
    if type(reader) is not int or reader < 1:
        raise MetadataError("Delta protocol has an invalid minReaderVersion")
    if reader > MAX_READER_VERSION:
        raise UnsupportedFeature(f"Delta reader version {reader} is not supported (maximum {MAX_READER_VERSION})")
    features = protocol.get("readerFeatures") or []
    if not isinstance(features, list):
        raise MetadataError("Delta readerFeatures must be a list")
    unsupported = sorted(str(f) for f in features if f not in SUPPORTED_READER_FEATURES)
    if unsupported:
        raise UnsupportedFeature(f"Delta reader feature(s) not supported: {', '.join(unsupported)}",
                                 hint="v2 checkpoints and catalog-managed tables need data not stored in the filesystem log.")


class DeltaPlugin(FormatPlugin):
    format = TableFormat.DELTA
    display_name = "Delta Lake"
    status = "supported"

    def detect(self, storage: AuthorizedStorage, location: str) -> DetectionResult | None:
        try:
            for obj in storage.list(join_uri(location, "_delta_log"), recursive=False):
                name = basename(obj.path)
                if _COMMIT_FILE.fullmatch(name) or _CHECKPOINT_SINGLE.fullmatch(name) or _CHECKPOINT_PART.fullmatch(name):
                    return DetectionResult(TableFormat.DELTA, location=location.rstrip("/"))
        except Exception:  # noqa: BLE001 - not listable or not a Delta table
            return None
        return None

    def load_table(self, storage, location, *, metadata_location=None, ident=None) -> DeltaTableHandle:
        location = location.rstrip("/")
        listing = list_log(storage, location)
        if not listing.commits and not listing.checkpoints:
            if listing.v2_checkpoints:
                raise UnsupportedFeature("Delta v2 checkpoints (sidecars) are not supported")
            raise MetadataError(f"No Delta commits found under {join_uri(location, '_delta_log')}")
        latest = max([*listing.commits, *listing.checkpoints])
        usable = {v: p for v, parts in listing.checkpoints.items() if (p := _complete_checkpoint(parts)) is not None}
        commit_versions = sorted(listing.commits)
        contiguous_from_zero = bool(commit_versions) and commit_versions[0] == 0 and commit_versions == list(range(0, commit_versions[-1] + 1)) and commit_versions[-1] == latest
        note: str | None = None
        checkpoint_version: int | None = None
        if contiguous_from_zero and (latest <= MAX_FULL_HISTORY_COMMITS or not usable):
            start = 0
        else:
            candidates = [v for v in sorted(usable, reverse=True)
                          if all(i in listing.commits for i in range(v + 1, latest + 1))]
            if not candidates:
                if listing.v2_checkpoints:
                    raise UnsupportedFeature("Delta v2 checkpoints (sidecars) are not supported")
                missing = next((i for i in range(commit_versions[0] if commit_versions else 0, latest + 1) if i not in listing.commits), None)
                incomplete = sorted(v for v in listing.checkpoints if v not in usable)
                reasons = [f"Delta transaction log is missing version {missing}" if missing is not None else "Delta log has no complete checkpoint or commit history",
                           "no complete checkpoint is available" + (f" (checkpoint {', '.join(map(str, incomplete))} is missing parts)" if incomplete else "")]
                raise MetadataError("; ".join(reasons), hint="A complete checkpoint, or every commit from version 0, is required to reconstruct the table.")
            checkpoint_version = candidates[0]
            start = checkpoint_version
            note = (f"History starts at checkpoint version {checkpoint_version}; earlier versions are not loaded."
                    if contiguous_from_zero is False else f"Long history: replay starts at checkpoint version {checkpoint_version}.")
        to_read = [v for v in sorted(listing.commits) if v > start or (checkpoint_version is None and v >= start)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            contents = list(pool.map(lambda v: _read_commit(storage, listing.commits[v][0]), to_read))
        commits: dict[int, list[dict[str, Any]]] = dict(zip(to_read, contents, strict=True))
        times = {v: m for v, (_, m) in listing.commits.items() if m is not None}
        if checkpoint_version is not None:
            commits[checkpoint_version] = _read_checkpoint(storage, usable[checkpoint_version])
            cp_times = [m for _, _, _, m in listing.checkpoints[checkpoint_version] if m is not None]
            if checkpoint_version not in times and cp_times:
                times[checkpoint_version] = max(cp_times)
        protocol = None
        for v in sorted(commits):
            for a in commits[v]:
                for kind in ("protocol", "metaData", "add", "remove"):
                    if kind in a and not isinstance(a[kind], dict):
                        raise MetadataError(f"Invalid {kind} action in Delta log")
                for kind in ("add", "remove"):
                    if kind in a and (not isinstance(a[kind].get("path"), str) or not a[kind]["path"]):
                        raise MetadataError(f"Invalid {kind} path in Delta log")
                if "protocol" in a:
                    protocol = a["protocol"]
                    validate_protocol(protocol)
        if protocol is None or not any("metaData" in a for acts in commits.values() for a in acts):
            raise MetadataError("Delta log does not contain a table schema and protocol")
        handle = DeltaTableHandle(location, commits, checkpoint_version=checkpoint_version, commit_times=times, storage=storage, ident=ident,
                                  history_complete=checkpoint_version is None, history_note=note)
        handle.checkpoint_versions = sorted(usable)
        return handle
