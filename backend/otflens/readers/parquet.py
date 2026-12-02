"""Parquet inspection: footer/row-group/column-chunk metadata and bounded row sampling.

Files are never loaded whole: metadata comes from the footer (size-checked first) and rows are streamed in
bounded batches with row-group pruning.
"""

from __future__ import annotations

import base64
import math
import struct
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from otflens.config import get_settings
from otflens.errors import MalformedFile, SizeLimitExceeded, ValidationFailed
from otflens.plugins.base import FileReaderPlugin
from otflens.storage.base import AuthorizedStorage

MAX_SCAN_ROWS = 5_000_000


def jsonable(v: Any) -> Any:
    if v is None or isinstance(v, bool | int | str):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)
    if isinstance(v, bytes | bytearray):
        return "0x" + bytes(v[:64]).hex() + ("…" if len(v) > 64 else "")
    if isinstance(v, datetime | date | time):
        return v.isoformat()
    if isinstance(v, timedelta):
        return str(v)
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [jsonable(x) for x in v]
    return str(v)


def _stat_value(v: Any) -> Any:
    return jsonable(v)


def _footer_guard(storage: AuthorizedStorage, path: str) -> int:
    info = storage.stat(path)
    if info is None:
        raise MalformedFile(f"File not found: {path}")
    if info.size < 12:
        raise MalformedFile("File is too small to be a Parquet file")
    tail = storage.read_range(path, info.size - 8, 8)
    if tail[4:] not in (b"PAR1", b"PARE"):
        raise MalformedFile("Not a Parquet file (missing PAR1 footer magic)", hint="The file may be truncated or in another format.")
    if tail[4:] == b"PARE":
        raise MalformedFile("Encrypted Parquet footers are not supported")
    (footer_len,) = struct.unpack("<I", tail[:4])
    limit = get_settings().max_parquet_footer_bytes
    if footer_len > limit:
        raise SizeLimitExceeded(f"Parquet footer is {footer_len} bytes which exceeds the {limit} byte limit")
    return info.size


class ParquetReader(FileReaderPlugin):
    name = "parquet"
    extensions = (".parquet", ".parq")

    def _open(self, storage: AuthorizedStorage, path: str) -> tuple[pq.ParquetFile, Any]:
        _footer_guard(storage, path)
        fh = storage.open(path)
        try:
            return pq.ParquetFile(fh), fh
        except (pa.ArrowInvalid, pa.ArrowIOError, OSError) as exc:
            fh.close()
            raise MalformedFile("Parquet footer cannot be parsed", hint=str(exc)[:200]) from exc

    # ------------------------------------------------------------------ metadata
    def inspect(self, storage: AuthorizedStorage, path: str, **options: Any) -> dict[str, Any]:
        pf, fh = self._open(storage, path)
        try:
            md = pf.metadata
            arrow_schema = pf.schema_arrow
            schema = []
            for i in range(len(md.schema)):
                col = md.schema.column(i)
                fid = None
                try:
                    f = arrow_schema.field(col.path.split(".")[0])
                    fid_raw = (f.metadata or {}).get(b"PARQUET:field_id")
                    fid = int(fid_raw) if fid_raw is not None else None
                except (KeyError, ValueError):
                    pass
                schema.append({
                    "name": col.path, "physical_type": col.physical_type, "logical_type": str(col.logical_type),
                    "converted_type": str(col.converted_type), "max_definition_level": col.max_definition_level,
                    "max_repetition_level": col.max_repetition_level, "field_id": fid,
                })
            max_rg = int(options.get("max_row_groups", 200))
            row_groups = []
            for g in range(min(md.num_row_groups, max_rg)):
                rg = md.row_group(g)
                cols = []
                for c in range(rg.num_columns):
                    cc = rg.column(c)
                    st = cc.statistics if cc.is_stats_set else None
                    cols.append({
                        "column": cc.path_in_schema, "physical_type": cc.physical_type, "compression": cc.compression,
                        "encodings": list(cc.encodings), "num_values": cc.num_values,
                        "total_compressed_size": cc.total_compressed_size, "total_uncompressed_size": cc.total_uncompressed_size,
                        "data_page_offset": cc.data_page_offset, "dictionary_page_offset": cc.dictionary_page_offset,
                        "has_dictionary_page": cc.has_dictionary_page,
                        "has_column_index": cc.has_column_index, "has_offset_index": cc.has_offset_index,
                        "statistics": None if st is None else {
                            "min": _stat_value(st.min) if st.has_min_max else None, "max": _stat_value(st.max) if st.has_min_max else None,
                            "null_count": st.null_count if st.has_null_count else None,
                            "distinct_count": st.distinct_count if st.has_distinct_count else None,
                        },
                    })
                row_groups.append({"index": g, "num_rows": rg.num_rows, "total_byte_size": rg.total_byte_size,
                                   "compressed_size": sum(x["total_compressed_size"] for x in cols), "columns": cols})
            kv = {}
            if md.metadata:
                for k, v in md.metadata.items():
                    ks = k.decode("utf-8", "replace")
                    kv[ks] = v.decode("utf-8", "replace")[:2000] if ks != "ARROW:schema" else "<arrow schema omitted>"
            return {
                "path": path, "created_by": md.created_by, "format_version": md.format_version, "num_rows": md.num_rows,
                "num_row_groups": md.num_row_groups, "num_columns": md.num_columns, "serialized_footer_size": md.serialized_size,
                "key_value_metadata": kv, "schema": schema, "row_groups": row_groups,
                "row_groups_truncated": md.num_row_groups > max_rg,
                "page_index_present": any(
                    md.row_group(g).column(c).has_column_index for g in range(min(md.num_row_groups, 5)) for c in range(md.num_columns)
                ),
            }
        finally:
            fh.close()

    # ------------------------------------------------------------------ rows
    def sample(self, storage: AuthorizedStorage, path: str, *, columns: list[str] | None = None, offset: int = 0, limit: int = 50,
               filters: dict[str, Any] | None = None, count_matches: bool = False, max_scan_rows: int = MAX_SCAN_ROWS) -> dict[str, Any]:
        """Bounded preview. ``filters`` are exact-value matches (AND). Row-range selection via ``offset``/``limit``."""
        settings = get_settings()
        limit = max(1, min(limit, settings.max_row_preview))
        if offset < 0:
            raise ValidationFailed("offset must be >= 0")
        pf, fh = self._open(storage, path)
        try:
            names = pf.schema_arrow.names
            if columns:
                unknown = [c for c in columns if c not in names]
                if unknown:
                    raise ValidationFailed(f"Unknown column(s): {', '.join(unknown)}", hint=f"Available: {', '.join(names)}")
            filters = filters or {}
            for c in filters:
                if c not in names:
                    raise ValidationFailed(f"Cannot filter on unknown column '{c}'")
            read_cols = list(dict.fromkeys([*(columns or names), *filters.keys()]))
            md = pf.metadata
            rows: list[dict[str, Any]] = []
            matched = 0
            scanned = 0
            skipped_groups = 0
            seen_rows = 0  # matched rows seen (for offset)
            truncated = False
            for g in range(md.num_row_groups):
                rg_rows = md.row_group(g).num_rows
                if filters and self._prune_group(pf, g, filters):
                    skipped_groups += 1
                    continue
                if not filters and not count_matches and seen_rows + rg_rows <= offset:
                    seen_rows += rg_rows  # row-range selection without reading the group
                    matched += rg_rows
                    continue
                if not filters and not count_matches and len(rows) >= limit:
                    break
                if scanned >= max_scan_rows:
                    truncated = True
                    break
                table = pf.read_row_group(g, columns=read_cols)
                scanned += table.num_rows
                if filters:
                    mask = None
                    for c, val in filters.items():
                        arr = table.column(c)
                        try:
                            target = pa.scalar(val, type=arr.type) if val is not None else None
                        except (pa.ArrowInvalid, pa.ArrowTypeError, ValueError):
                            target = pa.scalar(str(val))
                            arr = pc.cast(arr, pa.string(), safe=False)
                        m = pc.is_null(arr) if target is None else pc.fill_null(pc.equal(arr, target), False)
                        mask = m if mask is None else pc.and_(mask, m)
                    table = table.filter(mask)
                matched += table.num_rows
                if len(rows) < limit:
                    skip = max(0, offset - seen_rows)
                    take = table.slice(skip, limit - len(rows))
                    out_cols = columns or names
                    for r in take.select(out_cols).to_pylist():
                        rows.append({k: jsonable(v) for k, v in r.items()})
                seen_rows += table.num_rows
                if len(rows) >= limit and not count_matches:
                    break
            res = {"path": path, "columns": columns or names, "offset": offset, "limit": limit, "rows": rows,
                   "returned": len(rows), "row_groups_skipped_by_statistics": skipped_groups,
                   "rows_scanned": scanned, "scan_truncated": truncated}
            if count_matches:
                res["matching_rows"] = matched if not truncated else None
                res["matching_rows_lower_bound"] = matched
            elif not filters:
                res["total_rows"] = md.num_rows
            return res
        finally:
            fh.close()

    @staticmethod
    def _prune_group(pf: pq.ParquetFile, g: int, filters: dict[str, Any]) -> bool:
        """True when row-group statistics prove no row matches the exact-value filters."""
        rg = pf.metadata.row_group(g)
        names = {rg.column(i).path_in_schema: rg.column(i) for i in range(rg.num_columns)}
        for col, val in filters.items():
            cc = names.get(col)
            if cc is None or val is None or not cc.is_stats_set or not cc.statistics.has_min_max:
                continue
            try:
                lo, hi = cc.statistics.min, cc.statistics.max
                v = type(lo)(val) if not isinstance(lo, bytes) else str(val).encode()
                if v < lo or v > hi:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def read_positions(self, storage: AuthorizedStorage, path: str, *, limit: int = 1000) -> dict[str, Any]:
        """Position delete file preview: (file_path, pos) pairs and per-file counts."""
        res = self.sample(storage, path, limit=limit)
        return res


def encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(str(offset).encode()).decode()
