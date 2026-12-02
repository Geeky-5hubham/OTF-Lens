"""Manifest-list and manifest decoding (Avro via fastavro). Streams entries; never materialises a whole table."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import fastavro

from otflens.domain.models import (
    ColumnStats,
    EntryStatus,
    FileRef,
    FileStatistics,
    FileType,
)
from otflens.errors import MalformedFile, MetadataError
from otflens.formats.iceberg.types import decode_bound
from otflens.observability import MANIFEST_READS
from otflens.storage.base import AuthorizedStorage

CONTENT_DATA, CONTENT_POS_DELETES, CONTENT_EQ_DELETES = 0, 1, 2
STATUS_NAMES = {0: EntryStatus.EXISTING, 1: EntryStatus.ADDED, 2: EntryStatus.DELETED}


@dataclass
class ManifestInfo:
    path: str
    length: int | None
    partition_spec_id: int | None
    content: int  # 0 data, 1 deletes
    sequence_number: int | None
    min_sequence_number: int | None
    added_snapshot_id: int | None
    added_files_count: int | None
    existing_files_count: int | None
    deleted_files_count: int | None
    added_rows_count: int | None
    existing_rows_count: int | None
    deleted_rows_count: int | None
    partitions: list[dict[str, Any]] = field(default_factory=list)
    key_metadata: bool = False
    first_row_id: int | None = None
    source_snapshot_id: int | None = None  # snapshot whose manifest list referenced this manifest

    @property
    def content_name(self) -> str:
        return "deletes" if self.content == 1 else "data"

    @property
    def entry_count(self) -> int | None:
        parts = [self.added_files_count, self.existing_files_count, self.deleted_files_count]
        return None if all(p is None for p in parts) else sum(p or 0 for p in parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path, "length": self.length, "partition_spec_id": self.partition_spec_id, "content": self.content_name,
            "sequence_number": self.sequence_number, "min_sequence_number": self.min_sequence_number,
            "added_snapshot_id": str(self.added_snapshot_id) if self.added_snapshot_id is not None else None,
            "added_files_count": self.added_files_count, "existing_files_count": self.existing_files_count,
            "deleted_files_count": self.deleted_files_count, "added_rows_count": self.added_rows_count,
            "existing_rows_count": self.existing_rows_count, "deleted_rows_count": self.deleted_rows_count,
            "partitions": self.partitions, "has_key_metadata": self.key_metadata, "first_row_id": self.first_row_id,
        }


def _pick(rec: dict[str, Any], *names: str) -> Any:
    for n in names:
        if n in rec:
            return rec[n]
    return None


def _jsonable(v: Any) -> Any:
    if isinstance(v, bytes):
        return "0x" + v.hex()
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_jsonable(x) for x in v]
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def read_manifest_list(storage: AuthorizedStorage, path: str, source_snapshot_id: int | None = None) -> list[ManifestInfo]:
    try:
        with storage.open(path) as fh:
            records: list[dict[str, Any]] = list(fastavro.reader(fh))  # type: ignore[call-overload,arg-type]
    except (ValueError, OSError, StopIteration) as exc:
        if isinstance(exc, FileNotFoundError):
            raise
        raise MalformedFile(f"Manifest list cannot be decoded: {path}", hint=str(exc)[:200]) from exc
    out: list[ManifestInfo] = []
    for r in records:
        parts = []
        for p in r.get("partitions") or []:
            parts.append({
                "contains_null": p.get("contains_null"), "contains_nan": p.get("contains_nan"),
                "lower_bound": _jsonable(p.get("lower_bound")), "upper_bound": _jsonable(p.get("upper_bound")),
            })
        out.append(ManifestInfo(
            path=r["manifest_path"], length=r.get("manifest_length"), partition_spec_id=r.get("partition_spec_id"),
            content=r.get("content", 0) or 0, sequence_number=r.get("sequence_number"),
            min_sequence_number=r.get("min_sequence_number"), added_snapshot_id=r.get("added_snapshot_id"),
            added_files_count=_pick(r, "added_files_count", "added_data_files_count"),
            existing_files_count=_pick(r, "existing_files_count", "existing_data_files_count"),
            deleted_files_count=_pick(r, "deleted_files_count", "deleted_data_files_count"),
            added_rows_count=r.get("added_rows_count"), existing_rows_count=r.get("existing_rows_count"),
            deleted_rows_count=r.get("deleted_rows_count"), partitions=parts, key_metadata=r.get("key_metadata") is not None,
            first_row_id=r.get("first_row_id"), source_snapshot_id=source_snapshot_id,
        ))
    return out


@dataclass
class ManifestEntry:
    status: int
    snapshot_id: int | None
    sequence_number: int | None
    file_sequence_number: int | None
    data_file: dict[str, Any]


@dataclass
class ManifestHeader:
    schema: dict[str, Any] | None
    spec_id: int | None
    partition_spec: list[dict[str, Any]]
    format_version: int | None
    content: str | None
    avro_schema: dict[str, Any] | None = None


def _decode_meta(meta: dict[str, Any], key: str) -> Any:
    v = meta.get(key)
    if v is None:
        return None
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    try:
        return json.loads(v)
    except json.JSONDecodeError:
        return v


def _int_map(v: Any) -> dict[int, Any]:
    if not v:
        return {}
    if isinstance(v, dict):
        return {int(k): x for k, x in v.items()}
    return {int(e["key"]): e["value"] for e in v}


class ManifestReader:
    """Streaming reader for one manifest file."""

    def __init__(self, storage: AuthorizedStorage, info: ManifestInfo):
        self.storage = storage
        self.info = info
        self.header: ManifestHeader | None = None

    def iter_entries(self) -> Iterator[ManifestEntry]:
        MANIFEST_READS.inc()
        try:
            fh = self.storage.open(self.info.path)
        except FileNotFoundError as exc:  # pragma: no cover - mapped by storage layer in practice
            raise MetadataError(f"Manifest is missing: {self.info.path}") from exc
        with fh:
            try:
                reader: Any = fastavro.reader(fh)
                meta = reader.metadata
                self.header = ManifestHeader(
                    schema=_decode_meta(meta, "schema"), spec_id=_int_or_none(_decode_meta(meta, "partition-spec-id")),
                    partition_spec=_decode_meta(meta, "partition-spec") or [], format_version=_int_or_none(_decode_meta(meta, "format-version")),
                    content=_decode_meta(meta, "content"), avro_schema=reader.writer_schema if isinstance(reader.writer_schema, dict) else None,
                )
                for rec in reader:
                    status = rec["status"]
                    snap = rec.get("snapshot_id")
                    seq = rec.get("sequence_number")
                    fseq = rec.get("file_sequence_number")
                    # inheritance rules from the spec: null values on ADDED entries come from the manifest list
                    if status == 1:
                        if snap is None:
                            snap = self.info.added_snapshot_id
                        if seq is None:
                            seq = self.info.sequence_number
                        if fseq is None:
                            fseq = self.info.sequence_number
                    yield ManifestEntry(status, snap, seq, fseq, rec["data_file"])
            except (ValueError, KeyError, OSError, StopIteration) as exc:
                raise MalformedFile(f"Manifest cannot be decoded: {self.info.path}", hint=str(exc)[:200]) from exc

    def read_header(self) -> ManifestHeader:
        if self.header is None:
            with self.storage.open(self.info.path) as fh:
                reader: Any = fastavro.reader(fh)
                meta = reader.metadata
                self.header = ManifestHeader(
                    schema=_decode_meta(meta, "schema"), spec_id=_int_or_none(_decode_meta(meta, "partition-spec-id")),
                    partition_spec=_decode_meta(meta, "partition-spec") or [], format_version=_int_or_none(_decode_meta(meta, "format-version")),
                    content=_decode_meta(meta, "content"),
                )
        return self.header


def _int_or_none(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def entry_to_fileref(
    entry: ManifestEntry,
    info: ManifestInfo,
    *,
    field_types: dict[int, tuple[str, str]] | None = None,  # field id -> (column path, type string)
    spec_fields: list[tuple[str, int]] | None = None,  # (partition field name, ...)
    include_stats: bool = True,
) -> FileRef:
    df = entry.data_file
    content = df.get("content", 0) or 0
    fmt = (df.get("file_format") or "").upper()
    if content == CONTENT_DATA:
        ftype, ctype = FileType.DATA, "data"
    elif content == CONTENT_POS_DELETES:
        if fmt == "PUFFIN":
            ftype, ctype = FileType.DELETION_VECTOR, "deletion vector"
        else:
            ftype, ctype = FileType.POSITION_DELETE, "position deletes"
    else:
        ftype, ctype = FileType.EQUALITY_DELETE, "equality deletes"

    part = df.get("partition") or {}
    partition = {k: _jsonable(v) for k, v in part.items()} if isinstance(part, dict) else {}

    stats = None
    if include_stats:
        cols: dict[int, ColumnStats] = {}
        ft = field_types or {}

        def col(fid: int) -> ColumnStats:
            if fid not in cols:
                cols[fid] = ColumnStats(field_id=fid, column=ft.get(fid, (None, ""))[0])
            return cols[fid]

        for fid, v in _int_map(df.get("column_sizes")).items():
            col(fid).size_bytes = v
        for fid, v in _int_map(df.get("value_counts")).items():
            col(fid).value_count = v
        for fid, v in _int_map(df.get("null_value_counts")).items():
            col(fid).null_count = v
        for fid, v in _int_map(df.get("nan_value_counts")).items():
            col(fid).nan_count = v
        for fid, v in _int_map(df.get("lower_bounds")).items():
            col(fid).lower_bound = decode_bound(ft.get(fid, (None, ""))[1], v)
        for fid, v in _int_map(df.get("upper_bounds")).items():
            col(fid).upper_bound = decode_bound(ft.get(fid, (None, ""))[1], v)
        stats = FileStatistics(
            record_count=df.get("record_count") or 0, size_bytes=df.get("file_size_in_bytes") or 0,
            columns=[cols[k] for k in sorted(cols)], split_offsets=list(df.get("split_offsets") or []),
            sort_order_id=df.get("sort_order_id"),
        )

    return FileRef(
        path=df["file_path"], file_type=ftype, size_bytes=df.get("file_size_in_bytes"), record_count=df.get("record_count"),
        file_format=fmt or None, content_type=ctype, status=STATUS_NAMES.get(entry.status), partition=partition,
        partition_spec_id=info.partition_spec_id, snapshot_id=str(entry.snapshot_id) if entry.snapshot_id is not None else None,
        sequence_number=entry.sequence_number, file_sequence_number=entry.file_sequence_number, manifest_path=info.path,
        statistics=stats, referenced_data_file=df.get("referenced_data_file"), equality_ids=list(df.get("equality_ids") or []),
        content_offset=df.get("content_offset"), content_size_in_bytes=df.get("content_size_in_bytes"),
        first_row_id=df.get("first_row_id"),
    )
