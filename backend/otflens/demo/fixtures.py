"""Generator of real, spec-compliant Iceberg tables (V1/V2/V3) used by the demo seeder and the test-suite.

Writes Parquet data, position/equality delete files, V3 deletion vectors (Puffin), Avro manifests / manifest lists,
metadata.json files, statistics files, branches and tags. Failure scenarios (orphan / missing files) are explicit helpers.
Nothing here is imported by production request paths.
"""

from __future__ import annotations

import io
import json
import os
import struct
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol

import fastavro
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from otflens.readers.puffin import write_puffin
from otflens.readers.roaring import encode_deletion_vector
from otflens.storage.paths import local_path_from_uri

POS_DELETE_PATH_ID, POS_DELETE_POS_ID = 2147483546, 2147483545
DAY_EPOCH = date(1970, 1, 1)


def days(d: date) -> int:
    return (d - DAY_EPOCH).days


class Writer(Protocol):
    def write(self, uri: str, data: bytes) -> None: ...
    def delete(self, uri: str) -> None: ...


class LocalWriter:
    def write(self, uri: str, data: bytes) -> None:
        p = Path(local_path_from_uri(uri))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def delete(self, uri: str) -> None:
        Path(local_path_from_uri(uri)).unlink(missing_ok=True)


class S3Writer:
    def __init__(self, client):
        self.client = client

    def write(self, uri: str, data: bytes) -> None:
        bucket, _, key = uri.replace("s3://", "", 1).partition("/")
        self.client.put_object(Bucket=bucket, Key=key, Body=data)

    def delete(self, uri: str) -> None:
        bucket, _, key = uri.replace("s3://", "", 1).partition("/")
        self.client.delete_object(Bucket=bucket, Key=key)


# ----------------------------------------------------------------------------- type helpers
_ARROW = {
    "boolean": pa.bool_(), "int": pa.int32(), "long": pa.int64(), "float": pa.float32(), "double": pa.float64(),
    "date": pa.date32(), "timestamp": pa.timestamp("us"), "timestamptz": pa.timestamp("us", "UTC"), "string": pa.string(),
    "binary": pa.binary(),
}


def arrow_type(t: str) -> pa.DataType:
    if t.startswith("decimal"):
        p, s = t[8:-1].split(",")
        return pa.decimal128(int(p), int(s))
    return _ARROW[t]


def encode_bound(t: str, v: Any) -> bytes:
    if t == "boolean":
        return b"\x01" if v else b"\x00"
    if t == "int":
        return struct.pack("<i", v)
    if t == "date":
        return struct.pack("<i", days(v) if isinstance(v, date) and not isinstance(v, datetime) else v)
    if t == "long":
        return struct.pack("<q", v)
    if t in ("timestamp", "timestamptz"):
        if isinstance(v, datetime):
            epoch = datetime(1970, 1, 1, tzinfo=v.tzinfo)
            delta = v - epoch
            return struct.pack("<q", delta.days * 86_400_000_000 + delta.seconds * 1_000_000 + delta.microseconds)
        return struct.pack("<q", v)
    if t == "float":
        return struct.pack("<f", v)
    if t == "double":
        return struct.pack("<d", v)
    if t == "string":
        return v.encode("utf-8")
    if t == "binary":
        return bytes(v)
    if t.startswith("decimal"):
        return int(v.scaleb(int(t.split(",")[1][:-1]))).to_bytes(max(1, (int(v.scaleb(int(t.split(",")[1][:-1]))).bit_length() + 8) // 8), "big", signed=True)
    raise ValueError(f"no bound encoding for {t}")


def _avro_type(t: str) -> Any:
    return {"boolean": "boolean", "int": "int", "date": "int", "long": "long", "timestamp": "long", "timestamptz": "long",
            "float": "float", "double": "double", "string": "string", "binary": "bytes"}.get(t, "bytes" if not t.startswith("decimal") else "bytes")


def _transform_result_type(source_type: str, transform: str) -> str:
    if transform == "identity" or transform.startswith("truncate"):
        return source_type
    if transform == "void":
        return source_type
    return "int"  # bucket/year/month/day/hour


# ----------------------------------------------------------------------------- avro schemas
def _map_schema(kid: int, vid: int, vtype: Any) -> dict[str, Any]:
    return {
        "type": "array", "logicalType": "map",
        "items": {"type": "record", "name": f"k{kid}_v{vid}", "fields": [
            {"name": "key", "type": "int", "field-id": kid}, {"name": "value", "type": vtype, "field-id": vid}]},
    }


def manifest_entry_schema(version: int, partition_fields: list[dict[str, Any]], partition_types: dict[str, str]) -> dict[str, Any]:
    part_fields = [
        {"name": pf["name"], "type": ["null", _avro_type(partition_types[pf["name"]])], "default": None, "field-id": pf["field-id"]}
        for pf in partition_fields
    ]
    nullable = lambda t: ["null", t]  # noqa: E731
    df: list[dict[str, Any]] = []
    if version >= 2:
        df.append({"name": "content", "type": "int", "default": 0, "field-id": 134})
    df += [
        {"name": "file_path", "type": "string", "field-id": 100},
        {"name": "file_format", "type": "string", "field-id": 101},
        {"name": "partition", "type": {"type": "record", "name": "r102", "fields": part_fields}, "field-id": 102},
        {"name": "record_count", "type": "long", "field-id": 103},
        {"name": "file_size_in_bytes", "type": "long", "field-id": 104},
    ]
    if version == 1:
        df.append({"name": "block_size_in_bytes", "type": "long", "field-id": 105})
    df += [
        {"name": "column_sizes", "type": nullable(_map_schema(117, 118, "long")), "default": None, "field-id": 108},
        {"name": "value_counts", "type": nullable(_map_schema(119, 120, "long")), "default": None, "field-id": 109},
        {"name": "null_value_counts", "type": nullable(_map_schema(121, 122, "long")), "default": None, "field-id": 110},
        {"name": "nan_value_counts", "type": nullable(_map_schema(138, 139, "long")), "default": None, "field-id": 137},
        {"name": "lower_bounds", "type": nullable(_map_schema(126, 127, "bytes")), "default": None, "field-id": 125},
        {"name": "upper_bounds", "type": nullable(_map_schema(129, 130, "bytes")), "default": None, "field-id": 128},
        {"name": "key_metadata", "type": nullable("bytes"), "default": None, "field-id": 131},
        {"name": "split_offsets", "type": nullable({"type": "array", "items": "long", "element-id": 133}), "default": None, "field-id": 132},
    ]
    if version >= 2:
        df.append({"name": "equality_ids", "type": nullable({"type": "array", "items": "int", "element-id": 136}), "default": None, "field-id": 135})
    df.append({"name": "sort_order_id", "type": nullable("int"), "default": None, "field-id": 140})
    if version >= 3:
        df += [
            {"name": "first_row_id", "type": nullable("long"), "default": None, "field-id": 142},
            {"name": "referenced_data_file", "type": nullable("string"), "default": None, "field-id": 143},
            {"name": "content_offset", "type": nullable("long"), "default": None, "field-id": 144},
            {"name": "content_size_in_bytes", "type": nullable("long"), "default": None, "field-id": 145},
        ]
    elif version == 2:
        df.append({"name": "referenced_data_file", "type": nullable("string"), "default": None, "field-id": 143})
    entry: list[dict[str, Any]] = [{"name": "status", "type": "int", "field-id": 0}]
    if version == 1:
        entry.append({"name": "snapshot_id", "type": "long", "field-id": 1})
    else:
        entry += [
            {"name": "snapshot_id", "type": nullable("long"), "default": None, "field-id": 1},
            {"name": "sequence_number", "type": nullable("long"), "default": None, "field-id": 3},
            {"name": "file_sequence_number", "type": nullable("long"), "default": None, "field-id": 4},
        ]
    entry.append({"name": "data_file", "type": {"type": "record", "name": "r2", "fields": df}, "field-id": 2})
    return {"type": "record", "name": "manifest_entry", "fields": entry}


def manifest_list_schema(version: int) -> dict[str, Any]:
    nullable = lambda t: ["null", t]  # noqa: E731
    summary = {"type": "array", "items": {"type": "record", "name": "r508", "fields": [
        {"name": "contains_null", "type": "boolean", "field-id": 509},
        {"name": "contains_nan", "type": nullable("boolean"), "default": None, "field-id": 518},
        {"name": "lower_bound", "type": nullable("bytes"), "default": None, "field-id": 510},
        {"name": "upper_bound", "type": nullable("bytes"), "default": None, "field-id": 511}]}, "element-id": 508}
    f: list[dict[str, Any]] = [
        {"name": "manifest_path", "type": "string", "field-id": 500},
        {"name": "manifest_length", "type": "long", "field-id": 501},
        {"name": "partition_spec_id", "type": "int", "field-id": 502},
    ]
    if version >= 2:
        f += [{"name": "content", "type": "int", "field-id": 517}, {"name": "sequence_number", "type": "long", "field-id": 515},
              {"name": "min_sequence_number", "type": "long", "field-id": 516}]
    f.append({"name": "added_snapshot_id", "type": "long", "field-id": 503})
    if version == 1:
        f += [{"name": "added_data_files_count", "type": nullable("int"), "default": None, "field-id": 504},
              {"name": "existing_data_files_count", "type": nullable("int"), "default": None, "field-id": 505},
              {"name": "deleted_data_files_count", "type": nullable("int"), "default": None, "field-id": 506}]
    else:
        f += [{"name": "added_files_count", "type": "int", "field-id": 504}, {"name": "existing_files_count", "type": "int", "field-id": 505},
              {"name": "deleted_files_count", "type": "int", "field-id": 506}]
    f += [{"name": "added_rows_count", "type": "long" if version >= 2 else nullable("long"), "field-id": 512, **({} if version >= 2 else {"default": None})},
          {"name": "existing_rows_count", "type": "long" if version >= 2 else nullable("long"), "field-id": 513, **({} if version >= 2 else {"default": None})},
          {"name": "deleted_rows_count", "type": "long" if version >= 2 else nullable("long"), "field-id": 514, **({} if version >= 2 else {"default": None})},
          {"name": "partitions", "type": nullable(summary), "default": None, "field-id": 507},
          {"name": "key_metadata", "type": nullable("bytes"), "default": None, "field-id": 519}]
    if version >= 3:
        f.append({"name": "first_row_id", "type": nullable("long"), "default": None, "field-id": 520})
    return {"type": "record", "name": "manifest_file", "fields": f}


# ----------------------------------------------------------------------------- builder
@dataclass
class DataFileSpec:
    table: pa.Table
    partition: dict[str, Any] = field(default_factory=dict)
    spec_id: int | None = None
    row_group_size: int | None = None
    sort_order_id: int | None = None
    omit_stats: bool = False  # simulate writers that do not emit column metrics


@dataclass
class _Entry:
    status: int
    snapshot_id: int
    seq: int
    data_file: dict[str, Any]


@dataclass
class _Manifest:
    path: str
    content: int
    spec_id: int
    seq: int
    min_seq: int
    snapshot_id: int
    entries: list[_Entry]
    length: int = 0

    def counts(self) -> tuple[int, int, int, int, int, int]:
        a = [e for e in self.entries if e.status == 1]
        x = [e for e in self.entries if e.status == 0]
        d = [e for e in self.entries if e.status == 2]
        rows = lambda es: sum(e.data_file["record_count"] for e in es)  # noqa: E731
        return len(a), len(x), len(d), rows(a), rows(x), rows(d)


class IcebergFixtureTable:
    def __init__(self, writer: Writer, location: str, schema_fields: list[dict[str, Any]], *, format_version: int = 2,
                 partition_fields: list[dict[str, Any]] | None = None, properties: dict[str, str] | None = None,
                 start_ms: int | None = None, name: str = "table", sort_fields: list[dict[str, Any]] | None = None,
                 metadata_style: str = "uuid"):
        self.w = writer
        self.location = location.rstrip("/")
        self.version = format_version
        self.uuid = str(uuid.uuid4())
        self.name = name
        self.schemas = [{"type": "struct", "schema-id": 0, "fields": schema_fields}]
        self.last_column_id = _max_id(schema_fields)
        self.specs = [{"spec-id": 0, "fields": partition_fields or []}]
        self.last_partition_id = max([f["field-id"] for f in partition_fields or []] or [999])
        self.sort_orders = [{"order-id": 0, "fields": []}]
        if sort_fields:
            self.sort_orders.append({"order-id": 1, "fields": sort_fields})
        self.default_sort = 1 if sort_fields else 0
        self.properties = properties or {}
        self.snapshots: list[dict[str, Any]] = []
        self.snapshot_log: list[dict[str, Any]] = []
        self.metadata_log: list[dict[str, Any]] = []
        self.refs: dict[str, dict[str, Any]] = {}
        self.statistics: list[dict[str, Any]] = []
        self.seq = 0
        self.ts = start_ms or int(datetime(2026, 11, 1, 8, tzinfo=UTC).timestamp() * 1000)
        self.manifests: list[_Manifest] = []  # manifests of the head snapshot
        self.current_snapshot_id: int | None = None
        self.current_schema_id = 0
        self.default_spec_id = 0
        self.metadata_version = 0
        self.metadata_style = metadata_style
        self.next_row_id = 0
        self._snap_counter = 8812000 + (abs(hash(name)) % 1000) * 1000
        self.last_metadata_path: str | None = None
        self._prev_ts = self.ts
        self.written_paths: list[str] = []

    # ------------------------------------------------------------ helpers
    @property
    def schema(self) -> dict[str, Any]:
        return next(s for s in self.schemas if s["schema-id"] == self.current_schema_id)

    def _spec(self, spec_id: int) -> dict[str, Any]:
        return next(s for s in self.specs if s["spec-id"] == spec_id)

    def _field_types(self) -> dict[int, str]:
        out: dict[int, str] = {}
        for s in self.schemas:
            for f in s["fields"]:
                if isinstance(f["type"], str):
                    out[f["id"]] = f["type"]
        return out

    def _put(self, rel: str, data: bytes) -> str:
        uri = f"{self.location}/{rel}"
        self.w.write(uri, data)
        self.written_paths.append(uri)
        return uri

    def _next_ts(self, ts_ms: int | None, step_ms: int = 3_600_000) -> int:
        self.ts = ts_ms if ts_ms is not None else self.ts + step_ms
        return self.ts

    def _arrow_schema_with_ids(self, table: pa.Table) -> pa.Schema:
        ids = {f["name"]: f["id"] for f in self.schema["fields"]}
        fields = []
        for f in table.schema:
            md = {b"PARQUET:field_id": str(ids[f.name]).encode()} if f.name in ids else None
            fields.append(pa.field(f.name, f.type, nullable=True, metadata=md))
        return pa.schema(fields)

    # ------------------------------------------------------------ files
    def write_data_file(self, spec: DataFileSpec) -> dict[str, Any]:
        spec_id = spec.spec_id if spec.spec_id is not None else self.default_spec_id
        table = pa.Table.from_arrays(spec.table.columns, schema=self._arrow_schema_with_ids(spec.table))
        buf = io.BytesIO()
        pq.write_table(table, buf, row_group_size=spec.row_group_size or 128 * 1024, compression="snappy", write_statistics=True)
        data = buf.getvalue()
        part_path = "/".join(f"{k}={v}" for k, v in spec.partition.items())
        rel = f"data/{part_path + '/' if part_path else ''}{uuid.uuid4().hex[:16]}-{len(self.written_paths):05d}.parquet"
        uri = self._put(rel, data)
        types = self._field_types()
        ids = {f["name"]: f["id"] for f in self.schema["fields"]}
        sizes, counts, nulls, nans, lows, ups = [], [], [], [], [], []
        if not spec.omit_stats:
            for col in table.schema.names:
                fid = ids.get(col)
                if fid is None:
                    continue
                arr = table.column(col)
                t = types.get(fid, "")
                sizes.append({"key": fid, "value": max(1, arr.nbytes)})
                counts.append({"key": fid, "value": len(arr)})
                nulls.append({"key": fid, "value": arr.null_count})
                if t in ("float", "double"):
                    nans.append({"key": fid, "value": int(pc.sum(pc.is_nan(arr)).as_py() or 0)})
                if arr.null_count < len(arr) and t in _ARROW or t.startswith("decimal"):
                    mm = pc.min_max(arr)
                    lo, hi = mm["min"].as_py(), mm["max"].as_py()
                    if lo is not None:
                        lows.append({"key": fid, "value": encode_bound(t, lo)})
                        ups.append({"key": fid, "value": encode_bound(t, hi)})
        md = pq.read_metadata(io.BytesIO(data))
        offsets = [md.row_group(i).column(0).file_offset or 4 for i in range(md.num_row_groups)]
        df = {
            "content": 0, "file_path": uri, "file_format": "PARQUET", "partition": spec.partition, "record_count": table.num_rows,
            "file_size_in_bytes": len(data), "column_sizes": sizes or None, "value_counts": counts or None,
            "null_value_counts": nulls or None, "nan_value_counts": nans or None, "lower_bounds": lows or None,
            "upper_bounds": ups or None, "key_metadata": None, "split_offsets": offsets, "sort_order_id": spec.sort_order_id,
            "_spec_id": spec_id,
        }
        if self.version == 1:
            df["block_size_in_bytes"] = 67108864
        return df

    def write_position_deletes(self, deletes: dict[str, list[int]], *, spec_id: int | None = None, partition: dict[str, Any] | None = None) -> dict[str, Any]:
        paths, poss = [], []
        for p, positions in deletes.items():
            for pos in sorted(positions):
                paths.append(p)
                poss.append(pos)
        schema = pa.schema([
            pa.field("file_path", pa.string(), nullable=False, metadata={b"PARQUET:field_id": str(POS_DELETE_PATH_ID).encode()}),
            pa.field("pos", pa.int64(), nullable=False, metadata={b"PARQUET:field_id": str(POS_DELETE_POS_ID).encode()}),
        ])
        buf = io.BytesIO()
        pq.write_table(pa.Table.from_arrays([pa.array(paths), pa.array(poss, pa.int64())], schema=schema), buf)
        data = buf.getvalue()
        uri = self._put(f"data/{uuid.uuid4().hex[:16]}-deletes.parquet", data)
        return {
            "content": 1, "file_path": uri, "file_format": "PARQUET", "partition": partition or {}, "record_count": len(paths),
            "file_size_in_bytes": len(data), "referenced_data_file": next(iter(deletes)) if len(deletes) == 1 else None,
            "_spec_id": spec_id if spec_id is not None else self.default_spec_id,
        }

    def write_equality_deletes(self, column_values: dict[str, list[Any]], *, spec_id: int | None = None, partition: dict[str, Any] | None = None) -> dict[str, Any]:
        ids = {f["name"]: f["id"] for f in self.schema["fields"]}
        types = self._field_types()
        fields = [pa.field(c, arrow_type(types[ids[c]]), nullable=False, metadata={b"PARQUET:field_id": str(ids[c]).encode()}) for c in column_values]
        schema = pa.schema(fields)
        buf = io.BytesIO()
        pq.write_table(pa.Table.from_arrays([pa.array(v, f.type) for v, f in zip(column_values.values(), fields, strict=True)], schema=schema), buf)
        data = buf.getvalue()
        uri = self._put(f"data/{uuid.uuid4().hex[:16]}-eq-deletes.parquet", data)
        n = len(next(iter(column_values.values())))
        return {
            "content": 2, "file_path": uri, "file_format": "PARQUET", "partition": partition or {}, "record_count": n,
            "file_size_in_bytes": len(data), "equality_ids": [ids[c] for c in column_values],
            "_spec_id": spec_id if spec_id is not None else self.default_spec_id,
        }

    def write_deletion_vectors(self, deletes: dict[str, list[int]], *, spec_id: int | None = None, partition: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """One Puffin file with one deletion-vector-v1 blob per data file (V3)."""
        assert self.version >= 3, "deletion vectors require format version 3"
        blobs, order = [], []
        for p, positions in deletes.items():
            payload = encode_deletion_vector(positions)
            blobs.append(({"type": "deletion-vector-v1", "fields": [POS_DELETE_POS_ID], "snapshot-id": -1, "sequence-number": -1,
                           "properties": {"referenced-data-file": p, "cardinality": str(len(set(positions)))}}, payload))
            order.append((p, len(set(positions))))
        data, metas = write_puffin(blobs, {"created-by": "otflens-fixtures"})
        uri = self._put(f"data/{uuid.uuid4().hex[:16]}-dv.puffin", data)
        return [{
            "content": 1, "file_path": uri, "file_format": "PUFFIN", "partition": partition or {}, "record_count": card,
            "file_size_in_bytes": len(data), "referenced_data_file": p, "content_offset": m["offset"], "content_size_in_bytes": m["length"],
            "_spec_id": spec_id if spec_id is not None else self.default_spec_id,
        } for (p, card), m in zip(order, metas, strict=True)]

    # ------------------------------------------------------------ manifests
    def _write_manifest(self, content: int, spec_id: int, entries: list[_Entry], snapshot_id: int, seq: int) -> _Manifest:
        spec = self._spec(spec_id)
        types = self._field_types()
        ptypes = {f["name"]: _transform_result_type(types.get(f["source-id"], "string"), f["transform"]) for f in spec["fields"]}
        schema = manifest_entry_schema(self.version, spec["fields"], ptypes)
        records = []
        for e in entries:
            df = {k: v for k, v in e.data_file.items() if not k.startswith("_")}
            df.setdefault("content", 0)
            part = {pf["name"]: df["partition"].get(pf["name"]) for pf in spec["fields"]}
            df["partition"] = part
            for k in ("column_sizes", "value_counts", "null_value_counts", "nan_value_counts", "lower_bounds", "upper_bounds", "key_metadata",
                      "split_offsets", "equality_ids", "sort_order_id", "referenced_data_file", "content_offset", "content_size_in_bytes",
                      "first_row_id"):
                df.setdefault(k, None)
            rec: dict[str, Any] = {"status": e.status, "data_file": df}
            if self.version == 1:
                rec["snapshot_id"] = e.snapshot_id
                df.pop("content", None)
                for k in ("equality_ids", "referenced_data_file", "content_offset", "content_size_in_bytes", "first_row_id"):
                    df.pop(k, None)
            else:
                rec["snapshot_id"] = e.snapshot_id
                rec["sequence_number"] = e.seq
                rec["file_sequence_number"] = e.seq
                if self.version == 2:
                    for k in ("content_offset", "content_size_in_bytes", "first_row_id"):
                        df.pop(k, None)
            records.append(rec)
        meta = {
            "schema": json.dumps(self.schema), "partition-spec": json.dumps(spec["fields"]), "partition-spec-id": str(spec_id),
            "format-version": str(self.version), "content": "data" if content == 0 else "deletes",
        }
        buf = io.BytesIO()
        fastavro.writer(buf, fastavro.parse_schema(schema), records, metadata=meta, codec="deflate")
        data = buf.getvalue()
        path = self._put(f"metadata/{uuid.uuid4().hex}-m0.avro", data)
        return _Manifest(path=path, content=content, spec_id=spec_id, seq=seq, min_seq=min([e.seq for e in entries] or [seq]),
                         snapshot_id=snapshot_id, entries=entries, length=len(data))

    def _write_manifest_list(self, snapshot_id: int, manifests: list[_Manifest], first_row_id: int | None) -> str:
        records = []
        for m in manifests:
            a, x, d, ar, xr, dr = m.counts()
            rec: dict[str, Any] = {
                "manifest_path": m.path, "manifest_length": m.length, "partition_spec_id": m.spec_id, "added_snapshot_id": m.snapshot_id,
                "partitions": None, "key_metadata": None,
            }
            if self.version == 1:
                rec.update(added_data_files_count=a, existing_data_files_count=x, deleted_data_files_count=d,
                           added_rows_count=ar, existing_rows_count=xr, deleted_rows_count=dr)
            else:
                rec.update(content=m.content, sequence_number=m.seq, min_sequence_number=m.min_seq, added_files_count=a,
                           existing_files_count=x, deleted_files_count=d, added_rows_count=ar, existing_rows_count=xr, deleted_rows_count=dr)
            if self.version >= 3:
                rec["first_row_id"] = first_row_id if m.content == 0 else None
            records.append(rec)
        buf = io.BytesIO()
        meta = {"snapshot-id": str(snapshot_id), "format-version": str(self.version)}
        if self.version >= 2:
            meta["sequence-number"] = str(self.seq)
        fastavro.writer(buf, fastavro.parse_schema(manifest_list_schema(self.version)), records, metadata=meta, codec="deflate")
        return self._put(f"metadata/snap-{snapshot_id}-1-{uuid.uuid4()}.avro", buf.getvalue())

    # ------------------------------------------------------------ commits
    def commit(self, operation: str = "append", *, add: list[DataFileSpec | dict[str, Any]] | None = None,
               add_deletes: list[dict[str, Any]] | None = None, remove: list[str] | None = None, ts_ms: int | None = None,
               app_id: str | None = None, extra_summary: dict[str, str] | None = None, branch: str = "main",
               schema_change: bool = False) -> int:
        add = add or []
        add_deletes = add_deletes or []
        remove = set(remove or [])
        ts = self._next_ts(ts_ms)
        self._snap_counter += 7919
        snapshot_id = self._snap_counter
        parent = self.refs.get(branch, {}).get("snapshot-id") if self.snapshots else None
        if self.version >= 2:
            self.seq += 1
        seq = self.seq if self.version >= 2 else 0

        data_dfs = [a if isinstance(a, dict) else self.write_data_file(a) for a in add]
        new_manifests: list[_Manifest] = []
        # rewrite manifests that contain removed files
        kept: list[_Manifest] = []
        removed_files: list[dict[str, Any]] = []
        for m in self.manifests:
            hit = [e for e in m.entries if e.status != 2 and e.data_file["file_path"] in remove]
            if not hit:
                kept.append(m)
                continue
            entries = []
            for e in m.entries:
                if e.status == 2:
                    continue
                if e.data_file["file_path"] in remove:
                    entries.append(_Entry(2, snapshot_id, e.seq, e.data_file))
                    removed_files.append(e.data_file)
                else:
                    entries.append(_Entry(0, e.snapshot_id, e.seq, e.data_file))
            new_manifests.append(self._write_manifest(m.content, m.spec_id, entries, snapshot_id, seq))
        missing = remove - {d["file_path"] for d in removed_files}
        if missing:
            raise ValueError(f"cannot remove files that are not live: {sorted(missing)[:3]}")
        by_spec: dict[int, list[dict[str, Any]]] = {}
        for d in data_dfs:
            by_spec.setdefault(d["_spec_id"], []).append(d)
        for spec_id, dfs in by_spec.items():
            new_manifests.append(self._write_manifest(0, spec_id, [_Entry(1, snapshot_id, seq, d) for d in dfs], snapshot_id, seq))
        dby: dict[int, list[dict[str, Any]]] = {}
        for d in add_deletes:
            dby.setdefault(d["_spec_id"], []).append(d)
        for spec_id, dfs in dby.items():
            new_manifests.append(self._write_manifest(1, spec_id, [_Entry(1, snapshot_id, seq, d) for d in dfs], snapshot_id, seq))
        manifests = [*kept, *new_manifests]

        first_row_id = None
        added_rows_total = sum(d["record_count"] for d in data_dfs)
        if self.version >= 3:
            first_row_id = self.next_row_id
            self.next_row_id += added_rows_total
        mlist = self._write_manifest_list(snapshot_id, manifests, first_row_id)

        live = [e for m in manifests for e in m.entries if e.status != 2]
        data_live = [e for e in live if e.data_file.get("content", 0) == 0]
        del_live = [e for e in live if e.data_file.get("content", 0) != 0]
        summary = {
            "operation": operation, "added-data-files": str(len(data_dfs)), "added-records": str(added_rows_total),
            "added-files-size": str(sum(d["file_size_in_bytes"] for d in data_dfs)),
            "total-records": str(sum(e.data_file["record_count"] for e in data_live)),
            "total-files-size": str(sum(e.data_file["file_size_in_bytes"] for e in data_live)),
            "total-data-files": str(len(data_live)), "total-delete-files": str(len(del_live)),
            "total-position-deletes": str(sum(e.data_file["record_count"] for e in del_live if e.data_file.get("content") == 1)),
            "total-equality-deletes": str(sum(e.data_file["record_count"] for e in del_live if e.data_file.get("content") == 2)),
        }
        if removed_files:
            summary["deleted-data-files"] = str(len(removed_files))
            summary["deleted-records"] = str(sum(d["record_count"] for d in removed_files))
            summary["removed-files-size"] = str(sum(d["file_size_in_bytes"] for d in removed_files))
        if add_deletes:
            summary["added-delete-files"] = str(len(add_deletes))
            summary["added-position-delete-files"] = str(sum(1 for d in add_deletes if d["content"] == 1))
            summary["added-equality-delete-files"] = str(sum(1 for d in add_deletes if d["content"] == 2))
        if app_id:
            summary["app-id"] = app_id
        summary.update(extra_summary or {})
        snap: dict[str, Any] = {"snapshot-id": snapshot_id, "timestamp-ms": ts, "summary": summary, "manifest-list": mlist,
                                "schema-id": self.current_schema_id}
        if parent is not None:
            snap["parent-snapshot-id"] = parent
        if self.version >= 2:
            snap["sequence-number"] = seq
        if self.version >= 3:
            snap["first-row-id"] = first_row_id
            snap["added-rows"] = added_rows_total
        self.snapshots.append(snap)
        self.snapshot_log.append({"timestamp-ms": ts, "snapshot-id": snapshot_id})
        self.manifests = manifests
        self.current_snapshot_id = snapshot_id
        self.refs[branch] = {"snapshot-id": snapshot_id, "type": "branch", **({} if branch != "main" else {})}
        self._write_metadata(ts)
        return snapshot_id

    def live_data_files(self) -> list[dict[str, Any]]:
        return [e.data_file for m in self.manifests for e in m.entries if e.status != 2 and e.data_file.get("content", 0) == 0]

    # ------------------------------------------------------------ evolution & refs
    def set_schema(self, fields: list[dict[str, Any]]) -> int:
        sid = max(s["schema-id"] for s in self.schemas) + 1
        self.schemas.append({"type": "struct", "schema-id": sid, "fields": fields})
        self.current_schema_id = sid
        self.last_column_id = max(self.last_column_id, _max_id(fields))
        return sid

    def set_spec(self, fields: list[dict[str, Any]]) -> int:
        sid = max(s["spec-id"] for s in self.specs) + 1
        self.specs.append({"spec-id": sid, "fields": fields})
        self.default_spec_id = sid
        self.last_partition_id = max([self.last_partition_id, *[f["field-id"] for f in fields]])
        return sid

    def add_ref(self, name: str, kind: str, snapshot_id: int, **retention: int) -> None:
        r: dict[str, Any] = {"snapshot-id": snapshot_id, "type": kind}
        r.update({k.replace("_", "-"): v for k, v in retention.items()})
        self.refs[name] = r

    def write_statistics(self, snapshot_id: int | None = None, column_ids: list[int] | None = None) -> str:
        sid = snapshot_id or self.current_snapshot_id
        assert sid is not None
        fields = column_ids or [1]
        blobs = [({"type": "apache-datasketches-theta-v1", "fields": [f], "snapshot-id": sid, "sequence-number": self.seq,
                   "properties": {"ndv": "1000"}}, b"\x01\x02\x03otflens-fixture-sketch") for f in fields]
        data, metas = write_puffin(blobs, {"created-by": "otflens-fixtures"})
        uri = self._put(f"metadata/{sid}-{uuid.uuid4()}.stats", data)
        footer_size = struct.unpack("<I", data[-12:-8])[0]
        self.statistics.append({
            "snapshot-id": sid, "statistics-path": uri, "file-size-in-bytes": len(data), "file-footer-size-in-bytes": footer_size,
            "blob-metadata": [{"type": m["type"], "snapshot-id": sid, "sequence-number": self.seq, "fields": m["fields"], "properties": m["properties"]} for m in metas],
        })
        self._write_metadata(self.ts)
        return uri

    # ------------------------------------------------------------ failure scenarios
    def add_orphan(self, rel: str = "data/orphan-0001.parquet", payload: bytes = b"PAR1orphanPAR1") -> str:
        return self._put(rel, payload)

    def remove_physical(self, uri: str) -> None:
        self.w.delete(uri)

    # ------------------------------------------------------------ metadata
    def _write_metadata(self, ts: int) -> str:
        if self.last_metadata_path:  # the new metadata.json lists its predecessor, as the spec requires
            self.metadata_log.append({"timestamp-ms": self._prev_ts, "metadata-file": self.last_metadata_path})
        self._prev_ts = ts
        md: dict[str, Any] = {
            "format-version": self.version, "table-uuid": self.uuid, "location": self.location,
            "last-updated-ms": ts, "last-column-id": self.last_column_id, "current-schema-id": self.current_schema_id,
            "schemas": self.schemas, "default-spec-id": self.default_spec_id, "partition-specs": self.specs,
            "last-partition-id": self.last_partition_id, "default-sort-order-id": self.default_sort, "sort-orders": self.sort_orders,
            "properties": self.properties,
            "current-snapshot-id": self.current_snapshot_id if self.current_snapshot_id is not None else -1,
            "snapshots": self.snapshots, "snapshot-log": self.snapshot_log, "metadata-log": list(self.metadata_log),
        }
        if self.version >= 2:
            md["last-sequence-number"] = self.seq
            md["refs"] = self.refs
        else:
            md["schema"] = self.schema
            md["partition-spec"] = self._spec(self.default_spec_id)["fields"]
            if self.refs:
                md["refs"] = self.refs
        if self.version >= 3:
            md["next-row-id"] = self.next_row_id
        if self.statistics:
            md["statistics"] = self.statistics
        name = (f"{self.metadata_version:05d}-{uuid.uuid4()}.metadata.json" if self.metadata_style == "uuid"
                else f"v{self.metadata_version + 1}.metadata.json")
        path = self._put(f"metadata/{name}", json.dumps(md, indent=2).encode())
        if self.metadata_style != "uuid":
            self.w.write(f"{self.location}/metadata/version-hint.text", str(self.metadata_version + 1).encode())
        self.last_metadata_path = path
        self.metadata_version += 1
        return path


def _max_id(fields: list[dict[str, Any]]) -> int:
    m = 0
    for f in fields:
        m = max(m, f["id"])
        t = f["type"]
        if isinstance(t, dict):
            if t.get("type") == "struct":
                m = max(m, _max_id(t["fields"]))
            elif t.get("type") == "list":
                m = max(m, t["element-id"])
            elif t.get("type") == "map":
                m = max(m, t["key-id"], t["value-id"])
    return m


__all__ = [
    "DataFileSpec", "IcebergFixtureTable", "LocalWriter", "S3Writer", "days", "arrow_type", "encode_bound", "os",
]
