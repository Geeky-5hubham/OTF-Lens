"""Delete-file readers: position deletes, equality deletes and V3 deletion vectors."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pyarrow.parquet as pq

from otflens.errors import MalformedFile, UnsupportedFeature
from otflens.readers.parquet import ParquetReader, jsonable
from otflens.readers.puffin import PuffinReader
from otflens.readers.roaring import decode_deletion_vector
from otflens.storage.base import AuthorizedStorage

_parquet = ParquetReader()
_puffin = PuffinReader()


def inspect_position_deletes(storage: AuthorizedStorage, path: str, *, max_rows: int = 200_000, sample: int = 25) -> dict[str, Any]:
    if not path.lower().endswith(".parquet"):
        raise UnsupportedFeature("Only Parquet position-delete files are decoded", hint="Avro/ORC delete files are not supported by this build.")
    pf, fh = _parquet._open(storage, path)
    try:
        names = pf.schema_arrow.names
        if "file_path" not in names or "pos" not in names:
            raise MalformedFile("Position delete file lacks the required 'file_path' and 'pos' columns", details={"columns": names})
        per_file: Counter[str] = Counter()
        scanned = 0
        samples: list[dict[str, Any]] = []
        for batch in pf.iter_batches(batch_size=10_000, columns=["file_path", "pos"]):
            paths = batch.column("file_path").to_pylist()
            poss = batch.column("pos").to_pylist()
            for p, pos in zip(paths, poss, strict=True):
                per_file[p] += 1
                if len(samples) < sample:
                    samples.append({"file_path": p, "pos": pos})
            scanned += batch.num_rows
            if scanned >= max_rows:
                break
        total = pf.metadata.num_rows
        return {
            "kind": "position_deletes", "path": path, "total_rows": total, "rows_scanned": scanned, "scan_truncated": scanned < total,
            "referenced_data_files": len(per_file), "deletes_per_data_file": [{"file_path": k, "deleted_rows": v} for k, v in per_file.most_common(200)],
            "sample": samples,
        }
    finally:
        fh.close()


def inspect_equality_deletes(storage: AuthorizedStorage, path: str, *, equality_ids: list[int] | None = None, sample: int = 50) -> dict[str, Any]:
    if not path.lower().endswith(".parquet"):
        raise UnsupportedFeature("Only Parquet equality-delete files are decoded")
    pf, fh = _parquet._open(storage, path)
    try:
        schema = pf.schema_arrow
        cols = []
        for f in schema:
            fid = (f.metadata or {}).get(b"PARQUET:field_id")
            cols.append({"name": f.name, "type": str(f.type), "field_id": int(fid) if fid else None})
        rows = []
        for batch in pf.iter_batches(batch_size=sample):
            rows = [{k: jsonable(v) for k, v in r.items()} for r in batch.to_pylist()[:sample]]
            break
        return {"kind": "equality_deletes", "path": path, "total_rows": pf.metadata.num_rows, "equality_ids": equality_ids or [],
                "columns": cols, "sample": rows}
    finally:
        fh.close()


def inspect_deletion_vector(storage: AuthorizedStorage, puffin_path: str, offset: int, length: int, *, referenced_data_file: str | None = None,
                            data_file_records: int | None = None) -> dict[str, Any]:
    blob = _puffin.read_blob(storage, puffin_path, offset, length)
    dv = decode_deletion_vector(blob)
    problems = []
    if not dv.crc_valid:
        problems.append(f"CRC-32 mismatch: stored {dv.crc_expected:#010x}, computed {dv.crc_actual:#010x}")
    if data_file_records is not None and dv.max_position is not None and dv.max_position >= data_file_records:
        problems.append(f"Deleted position {dv.max_position} is beyond the data file's {data_file_records} records")
    return {
        "kind": "deletion_vector", "puffin_path": puffin_path, "offset": offset, "length": length, "encoding": "deletion-vector-v1",
        "referenced_data_file": referenced_data_file, "cardinality": dv.cardinality, "max_position": dv.max_position,
        "ranges": [[a, b] for a, b in dv.ranges], "ranges_truncated": sum(b - a + 1 for a, b in dv.ranges) < dv.cardinality,
        "crc32_valid": dv.crc_valid, "crc32_stored": dv.crc_expected, "crc32_computed": dv.crc_actual,
        "data_file_records": data_file_records,
        "deleted_fraction": (dv.cardinality / data_file_records) if data_file_records else None,
        "problems": problems,
    }


def position_delete_count(path_meta: pq.FileMetaData) -> int:
    return path_meta.num_rows
