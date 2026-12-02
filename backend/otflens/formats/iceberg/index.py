"""On-disk (SQLite) index of every manifest entry of a table's history.

Rationale: tables can hold millions of files. The index is built once per immutable metadata file by streaming
manifests with bounded concurrency; the file explorer, analytics, diagnostics and planners then query it with SQL
(pagination, filters, grouping) instead of holding files in memory.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from otflens.errors import JobCancelled, OtfLensError
from otflens.formats.iceberg.manifests import (
    CONTENT_DATA,
    CONTENT_EQ_DELETES,
    ManifestInfo,
    ManifestReader,
    entry_to_fileref,
)
from otflens.formats.iceberg.metadata import IcebergMetadata
from otflens.observability import CACHE_EVENTS
from otflens.storage.base import AuthorizedStorage

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS manifests (
  path TEXT PRIMARY KEY, length INTEGER, spec_id INTEGER, content INTEGER, seq INTEGER, min_seq INTEGER,
  added_snapshot_id INTEGER, added_files INTEGER, existing_files INTEGER, deleted_files INTEGER,
  added_rows INTEGER, existing_rows INTEGER, deleted_rows INTEGER, partitions_json TEXT,
  status TEXT DEFAULT 'pending', error TEXT, entries_read INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS manifest_snapshots (manifest TEXT, snapshot_id INTEGER, PRIMARY KEY (manifest, snapshot_id));
CREATE INDEX IF NOT EXISTS ix_ms_snap ON manifest_snapshots(snapshot_id);
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY, manifest TEXT NOT NULL, path TEXT NOT NULL, file_type TEXT, content INTEGER, status INTEGER,
  format TEXT, size INTEGER, records INTEGER, partition_json TEXT, partition_key TEXT, spec_id INTEGER, snapshot_id INTEGER,
  seq INTEGER, fseq INTEGER, ref_file TEXT, dv_offset INTEGER, dv_size INTEGER, eq_ids TEXT, stats_json TEXT,
  n_bounds INTEGER DEFAULT 0, n_nulls INTEGER DEFAULT 0, n_counts INTEGER DEFAULT 0, n_cols INTEGER DEFAULT 0,
  first_row_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_e_manifest ON entries(manifest);
CREATE INDEX IF NOT EXISTS ix_e_path ON entries(path);
CREATE INDEX IF NOT EXISTS ix_e_type ON entries(file_type);
CREATE INDEX IF NOT EXISTS ix_e_part ON entries(partition_key);
CREATE INDEX IF NOT EXISTS ix_e_ref ON entries(ref_file);
"""

_build_locks: dict[str, threading.Lock] = {}
_build_locks_guard = threading.Lock()

ProgressFn = Callable[[float, str], None]


def cache_dir() -> Path:
    d = Path(os.environ.get("OTFLENS_CACHE_DIR") or Path(tempfile.gettempdir()) / "otflens-cache")
    d.mkdir(parents=True, exist_ok=True)
    return d


def index_path_for(metadata_location: str, namespace: str = "") -> Path:
    h = hashlib.sha256(f"{namespace}|{metadata_location}".encode()).hexdigest()[:40]
    return cache_dir() / f"idx-{h}.sqlite"


FILE_SORT_COLUMNS = {
    "path": "e.path", "size": "e.size", "records": "e.records", "status": "e.status", "partition": "e.partition_key",
    "type": "e.file_type", "snapshot": "e.snapshot_id", "manifest": "e.manifest", "format": "e.format", "seq": "e.seq",
}
GROUP_COLUMNS = {
    "partition": "e.partition_key", "manifest": "e.manifest", "format": "e.format", "snapshot": "e.snapshot_id",
    "content": "e.file_type", "status": "e.status",
}
STATUS_BY_NAME = {"existing": 0, "added": 1, "deleted": 2}


@dataclass
class FileFilter:
    manifest: str | None = None
    file_type: list[str] | None = None
    status: list[str] | None = None
    path_contains: str | None = None
    partition_contains: str | None = None
    file_format: str | None = None
    added_in_snapshot: str | None = None
    min_size: int | None = None
    max_size: int | None = None
    live_only: bool = True
    bounds_field_id: int | None = None
    bounds_value: Any = None

    def to_sql(self) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if self.bounds_field_id is not None and self.bounds_value is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM json_each(e.stats_json) j WHERE json_extract(j.value,'$.field_id') = ? "
                "AND json_extract(j.value,'$.lower_bound') <= ? AND json_extract(j.value,'$.upper_bound') >= ?)")
            args += [self.bounds_field_id, self.bounds_value, self.bounds_value]
        if self.manifest:
            clauses.append("e.manifest = ?")
            args.append(self.manifest)
        if self.file_type:
            clauses.append(f"e.file_type IN ({','.join('?' * len(self.file_type))})")
            args += self.file_type
        if self.status:
            codes = [STATUS_BY_NAME[s] for s in self.status if s in STATUS_BY_NAME]
            if codes:
                clauses.append(f"e.status IN ({','.join('?' * len(codes))})")
                args += codes
        elif self.live_only:
            clauses.append("e.status != 2")
        if self.path_contains:
            clauses.append("e.path LIKE ? ESCAPE '\\'")
            args.append("%" + _like(self.path_contains) + "%")
        if self.partition_contains:
            clauses.append("e.partition_key LIKE ? ESCAPE '\\'")
            args.append("%" + _like(self.partition_contains) + "%")
        if self.file_format:
            clauses.append("UPPER(e.format) = ?")
            args.append(self.file_format.upper())
        if self.added_in_snapshot:
            clauses.append("e.snapshot_id = ?")
            args.append(int(self.added_in_snapshot))
        if self.min_size is not None:
            clauses.append("e.size >= ?")
            args.append(self.min_size)
        if self.max_size is not None:
            clauses.append("e.size <= ?")
            args.append(self.max_size)
        return (" AND ".join(clauses) or "1=1"), args


def _like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class FileIndex:
    def __init__(self, path: Path):
        self.path = path

    # ---------------------------------------------------------------- connection helpers
    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.path, timeout=60)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            yield c
            c.commit()
        finally:
            c.close()

    def is_built(self) -> bool:
        if not self.path.exists():
            return False
        try:
            with self.conn() as c:
                row = c.execute("SELECT v FROM meta WHERE k='complete'").fetchone()
                return bool(row and row["v"] == "1")
        except sqlite3.Error:
            return False

    # ---------------------------------------------------------------- build
    def build(
        self,
        storage: AuthorizedStorage,
        md: IcebergMetadata,
        manifests_by_snapshot: dict[int, list[ManifestInfo]],
        *,
        concurrency: int = 8,
        progress: ProgressFn | None = None,
        cancel: Callable[[], None] | None = None,
    ) -> None:
        key = str(self.path)
        with _build_locks_guard:
            lock = _build_locks.setdefault(key, threading.Lock())
        with lock:
            if self.is_built():
                CACHE_EVENTS.labels("file_index", "hit").inc()
                return
            CACHE_EVENTS.labels("file_index", "miss").inc()
            if self.path.exists():
                self.path.unlink(missing_ok=True)
            tmp = FileIndex(self.path.with_suffix(".building"))
            tmp.path.unlink(missing_ok=True)
            tmp._build(storage, md, manifests_by_snapshot, concurrency, progress, cancel)
            for suffix in ("-wal", "-shm"):
                Path(str(tmp.path) + suffix).unlink(missing_ok=True)
            os.replace(tmp.path, self.path)

    def _build(self, storage, md, manifests_by_snapshot, concurrency, progress, cancel) -> None:
        unique: dict[str, ManifestInfo] = {}
        with self.conn() as c:
            c.executescript(SCHEMA)
            for sid, infos in manifests_by_snapshot.items():
                for m in infos:
                    unique.setdefault(m.path, m)
                    c.execute("INSERT OR IGNORE INTO manifest_snapshots VALUES (?,?)", (m.path, sid))
            for m in unique.values():
                c.execute(
                    "INSERT OR REPLACE INTO manifests (path,length,spec_id,content,seq,min_seq,added_snapshot_id,added_files,"
                    "existing_files,deleted_files,added_rows,existing_rows,deleted_rows,partitions_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (m.path, m.length, m.partition_spec_id, m.content, m.sequence_number, m.min_sequence_number, m.added_snapshot_id,
                     m.added_files_count, m.existing_files_count, m.deleted_files_count, m.added_rows_count, m.existing_rows_count,
                     m.deleted_rows_count, json.dumps(m.partitions)),
            )
        field_types = field_type_map(md)
        spec_names = {s.spec_id: [f.name for f in s.fields] for s in md.specs}
        total = len(unique)
        done = 0

        def work(m: ManifestInfo):
            rows = []
            reader = ManifestReader(storage, m)
            try:
                for entry in reader.iter_entries():
                    if cancel:
                        cancel()
                    ref = entry_to_fileref(entry, m, field_types=field_types, include_stats=True)
                    rows.append(_row(m, ref, spec_names))
                return m, rows, None
            except JobCancelled:
                raise
            except OtfLensError as exc:
                return m, rows, (type(exc).__name__, exc.message)
            except Exception as exc:  # noqa: BLE001 - recorded as a manifest error, never swallowed silently
                return m, rows, ("unexpected", f"{type(exc).__name__}: {exc}")

        with self.conn() as c, ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            pending: set[Any] = set()
            it = iter(unique.values())
            exhausted = False
            while pending or not exhausted:
                while not exhausted and len(pending) < concurrency * 2:
                    try:
                        pending.add(pool.submit(work, next(it)))
                    except StopIteration:
                        exhausted = True
                if not pending:
                    break
                finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                for fut in finished:
                    m, rows, err = fut.result()
                    c.executemany(
                        "INSERT INTO entries (manifest,path,file_type,content,status,format,size,records,partition_json,partition_key,spec_id,"
                        "snapshot_id,seq,fseq,ref_file,dv_offset,dv_size,eq_ids,stats_json,n_bounds,n_nulls,n_counts,n_cols,first_row_id) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                    status = "ok" if err is None else ("missing" if "Missing" in err[0] or "NotFound" in err[1] or "not found" in err[1].lower() else "unreadable")
                    c.execute("UPDATE manifests SET status=?, error=?, entries_read=? WHERE path=?",
                              (status, err[1] if err else None, len(rows), m.path))
                    done += 1
                    if progress:
                        progress(done / max(total, 1), f"Read manifest {done}/{total}")
                    c.commit()
            c.execute("INSERT OR REPLACE INTO meta VALUES ('complete','1')")
            c.execute("INSERT OR REPLACE INTO meta VALUES ('metadata_location',?)", (md.metadata_location or "",))

    # ---------------------------------------------------------------- queries
    def _snapshot_join(self, snapshot_id: int | None) -> tuple[str, list[Any]]:
        if snapshot_id is None:
            return "", []
        return " JOIN manifest_snapshots ms ON ms.manifest = e.manifest AND ms.snapshot_id = ? ", [snapshot_id]

    def query_files(self, snapshot_id: int | None, flt: FileFilter, *, sort: str = "path", desc: bool = False,
                    offset: int = 0, limit: int = 100) -> tuple[list[sqlite3.Row], int]:
        join, jargs = self._snapshot_join(snapshot_id)
        where, wargs = flt.to_sql()
        col = FILE_SORT_COLUMNS.get(sort, "e.path")
        with self.conn() as c:
            total = c.execute(f"SELECT COUNT(*) FROM entries e {join} WHERE {where}", jargs + wargs).fetchone()[0]
            rows = c.execute(
                f"SELECT e.* FROM entries e {join} WHERE {where} ORDER BY {col} {'DESC' if desc else 'ASC'}, e.id LIMIT ? OFFSET ?",
                jargs + wargs + [limit, offset],
            ).fetchall()
        return rows, total

    def group_stats(self, snapshot_id: int | None, group_by: str, flt: FileFilter, *, offset: int = 0, limit: int = 200,
                    sort: str = "key", desc: bool = False) -> tuple[list[dict[str, Any]], int]:
        join, jargs = self._snapshot_join(snapshot_id)
        where, wargs = flt.to_sql()
        gcol = GROUP_COLUMNS.get(group_by)
        if gcol is None:
            raise ValueError(f"Unsupported grouping '{group_by}'")
        order = {"key": "grp", "files": "files", "records": "records", "bytes": "bytes", "avg": "avg_size"}.get(sort, "grp")
        with self.conn() as c:
            total = c.execute(f"SELECT COUNT(DISTINCT {gcol}) FROM entries e {join} WHERE {where}", jargs + wargs).fetchone()[0]
            rows = c.execute(
                f"SELECT {gcol} AS grp, COUNT(*) AS files, COALESCE(SUM(e.records),0) AS records, COALESCE(SUM(e.size),0) AS bytes, "
                f"COALESCE(AVG(e.size),0) AS avg_size, COALESCE(MIN(e.size),0) AS min_size, COALESCE(MAX(e.size),0) AS max_size "
                f"FROM entries e {join} WHERE {where} GROUP BY {gcol} ORDER BY {order} {'DESC' if desc else 'ASC'} LIMIT ? OFFSET ?",
                jargs + wargs + [limit, offset],
            ).fetchall()
        return [dict(r) for r in rows], total

    def iter_live(self, snapshot_id: int | None, file_types: list[str] | None = None, batch: int = 5000) -> Iterator[sqlite3.Row]:
        join, jargs = self._snapshot_join(snapshot_id)
        flt = FileFilter(file_type=file_types)
        where, wargs = flt.to_sql()
        c = sqlite3.connect(self.path, timeout=60)
        c.row_factory = sqlite3.Row
        try:
            cur = c.execute(f"SELECT e.* FROM entries e {join} WHERE {where} ORDER BY e.id", jargs + wargs)
            while True:
                rows = cur.fetchmany(batch)
                if not rows:
                    break
                yield from rows
        finally:
            c.close()

    def scalar(self, sql: str, args: list[Any] | None = None) -> Any:
        with self.conn() as c:
            row = c.execute(sql, args or []).fetchone()
            return row[0] if row else None

    def rows(self, sql: str, args: list[Any] | None = None) -> list[dict[str, Any]]:
        with self.conn() as c:
            return [dict(r) for r in c.execute(sql, args or []).fetchall()]

    def snapshot_totals(self, snapshot_id: int) -> dict[str, Any]:
        join, jargs = self._snapshot_join(snapshot_id)
        rows = self.rows(
            f"SELECT e.file_type AS t, COUNT(*) AS files, COALESCE(SUM(e.size),0) AS bytes, COALESCE(SUM(e.records),0) AS records "
            f"FROM entries e {join} WHERE e.status != 2 GROUP BY e.file_type", jargs)
        return {r["t"]: r for r in rows}

    def manifests_for_snapshot(self, snapshot_id: int) -> list[dict[str, Any]]:
        return self.rows(
            "SELECT m.* FROM manifests m JOIN manifest_snapshots ms ON ms.manifest = m.path WHERE ms.snapshot_id = ? ORDER BY m.seq, m.path",
            [snapshot_id])

    def file_history(self, path: str) -> list[dict[str, Any]]:
        return self.rows(
            "SELECT e.*, (SELECT GROUP_CONCAT(ms.snapshot_id) FROM manifest_snapshots ms WHERE ms.manifest = e.manifest) AS in_snapshots "
            "FROM entries e WHERE e.path = ? ORDER BY e.id", [path])

    def referenced_paths(self, snapshot_ids: list[int] | None = None) -> set[str]:
        """Paths of files that are live (status != DELETED) in any of the snapshots (or any manifest when None)."""
        if snapshot_ids is None:
            sql, args = "SELECT DISTINCT path FROM entries WHERE status != 2", []
        else:
            sql = ("SELECT DISTINCT e.path FROM entries e JOIN manifest_snapshots ms ON ms.manifest = e.manifest "
                   f"WHERE e.status != 2 AND ms.snapshot_id IN ({','.join('?' * len(snapshot_ids))})")
            args = list(snapshot_ids)
        with self.conn() as c:
            return {r[0] for r in c.execute(sql, args)}

    def path_snapshot_map(self) -> dict[str, set[int]]:
        out: dict[str, set[int]] = {}
        with self.conn() as c:
            for r in c.execute(
                "SELECT e.path, ms.snapshot_id FROM entries e JOIN manifest_snapshots ms ON ms.manifest = e.manifest WHERE e.status != 2"
            ):
                out.setdefault(r[0], set()).add(r[1])
        return out


def field_type_map(md: IcebergMetadata) -> dict[int, tuple[str, str]]:
    out: dict[int, tuple[str, str]] = {}
    for schema in md.schemas:  # later schemas win; field ids are stable
        for fid, (path, f) in schema.flat().items():
            out[fid] = (path, f.type)
    return out


def _row(m: ManifestInfo, ref, spec_names: dict[int, list[str]]) -> tuple:
    part = ref.partition
    pkey = "/".join(f"{k}={'__HIVE_DEFAULT__' if v is None else v}" for k, v in part.items()) if part else ""
    st = ref.statistics
    cols = st.columns if st else []
    n_bounds = sum(1 for c in cols if c.lower_bound is not None and c.upper_bound is not None)
    n_nulls = sum(1 for c in cols if c.null_count is not None)
    n_counts = sum(1 for c in cols if c.value_count is not None)
    stats_json = json.dumps([c.model_dump(exclude_none=True) for c in cols], default=str) if cols else None
    status_code = {"existing": 0, "added": 1, "deleted": 2}.get(ref.status.value if ref.status else "existing", 0)
    return (
        m.path, ref.path, ref.file_type.value, {"data": 0, "position_delete": 1, "deletion_vector": 1, "equality_delete": 2}[ref.file_type.value],
        status_code, ref.file_format, ref.size_bytes, ref.record_count, json.dumps(part, default=str), pkey, ref.partition_spec_id,
        int(ref.snapshot_id) if ref.snapshot_id is not None else None, ref.sequence_number, ref.file_sequence_number,
        ref.referenced_data_file, ref.content_offset, ref.content_size_in_bytes, json.dumps(ref.equality_ids) if ref.equality_ids else None,
        stats_json, n_bounds, n_nulls, n_counts, len(cols), ref.first_row_id,
    )


def row_to_fileref(r: sqlite3.Row | dict[str, Any], *, with_stats: bool = False):
    from otflens.domain.models import ColumnStats, EntryStatus, FileRef, FileStatistics, FileType

    d = dict(r)
    stats = None
    if with_stats and d.get("stats_json"):
        stats = FileStatistics(
            record_count=d.get("records") or 0, size_bytes=d.get("size") or 0,
            columns=[ColumnStats(**c) for c in json.loads(d["stats_json"])],
        )
    return FileRef(
        path=d["path"], file_type=FileType(d["file_type"]), size_bytes=d["size"], record_count=d["records"], file_format=d["format"],
        content_type={"data": "data", "position_delete": "position deletes", "equality_delete": "equality deletes",
                      "deletion_vector": "deletion vector"}.get(d["file_type"]),
        status={0: EntryStatus.EXISTING, 1: EntryStatus.ADDED, 2: EntryStatus.DELETED}.get(d["status"]),
        partition=json.loads(d["partition_json"]) if d.get("partition_json") else {}, partition_spec_id=d["spec_id"],
        snapshot_id=str(d["snapshot_id"]) if d["snapshot_id"] is not None else None, sequence_number=d["seq"],
        file_sequence_number=d["fseq"], manifest_path=d["manifest"], statistics=stats, referenced_data_file=d["ref_file"],
        equality_ids=json.loads(d["eq_ids"]) if d.get("eq_ids") else [], content_offset=d["dv_offset"], content_size_in_bytes=d["dv_size"],
        first_row_id=d.get("first_row_id"),
    )


__all__ = ["FileFilter", "FileIndex", "index_path_for", "row_to_fileref", "field_type_map", "CONTENT_DATA", "CONTENT_EQ_DELETES"]
