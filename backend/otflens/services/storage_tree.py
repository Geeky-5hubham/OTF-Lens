"""Physical storage layout: metadata-driven tree, storage-driven tree and their comparison.

Everything is materialised in the table's SQLite index (table ``paths``) so trees of millions of files can be browsed
with pagination and lazy expansion. A path is only an orphan when *no* metadata structure references it - files kept
alive by retained historical snapshots, manifests, metadata-log entries, statistics files etc. are never orphans.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from otflens.domain.models import FileRole
from otflens.errors import JobCancelled, StorageError
from otflens.formats.iceberg.plugin import IcebergTableHandle
from otflens.storage.paths import basename, normalize_uri, prefix_contains

PATHS_SCHEMA = """
DROP TABLE IF EXISTS paths;
CREATE TABLE paths (
  path TEXT PRIMARY KEY, dir TEXT, name TEXT, kind TEXT, in_meta INTEGER DEFAULT 0, in_storage INTEGER DEFAULT NULL,
  size_storage INTEGER, size_meta INTEGER, mtime_ms INTEGER, records INTEGER, partition_key TEXT,
  live_current INTEGER DEFAULT 0, live_any INTEGER DEFAULT 0, deleted_only INTEGER DEFAULT 0,
  outside INTEGER DEFAULT 0, role TEXT, snapshot_count INTEGER DEFAULT 0, recent INTEGER DEFAULT 0
);
CREATE INDEX ix_paths_dir ON paths(dir);
CREATE INDEX ix_paths_role ON paths(role);
"""


def canon(path: str) -> str:
    """Cheap canonical form so metadata paths and storage listings compare equal."""
    for old in ("s3a://", "s3n://"):
        if path.startswith(old):
            return "s3://" + path[len(old):]
    if path.startswith("file:/") and not path.startswith("file:///"):
        return "file:///" + path[len("file:/"):].lstrip("/")
    return path


def _dir_of(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""


def build_paths(handle: IcebergTableHandle, storage, *, list_storage: bool = True, max_objects: int = 2_000_000,
                orphan_grace_ms: int = 3 * 24 * 3600 * 1000, progress: Callable[[float, str], None] | None = None,
                cancel: Callable[[], None] | None = None, extra_prefixes: list[str] | None = None) -> dict[str, Any]:
    idx = handle.ensure_index(progress=lambda f, m: progress and progress(f * 0.5, m), cancel=cancel)
    md = handle.md
    cur = md.current_snapshot_id
    now = int(time.time() * 1000)
    info: dict[str, Any] = {"listed": False, "listing_error": None, "objects": 0, "listing_truncated": False}
    with idx.conn() as c:
        c.executescript(PATHS_SCHEMA)
        # --- data & delete files referenced by manifest entries
        cur_paths = idx.referenced_paths([cur]) if cur is not None else set()
        rows = c.execute(
            "SELECT e.path, e.file_type, MAX(e.size) size, MAX(e.records) records, MAX(e.partition_key) pk, "
            "MAX(CASE WHEN e.status != 2 THEN 1 ELSE 0 END) live_any FROM entries e GROUP BY e.path").fetchall()
        n_snap = {r[0]: r[1] for r in c.execute(
            "SELECT e.path, COUNT(DISTINCT ms.snapshot_id) FROM entries e JOIN manifest_snapshots ms ON ms.manifest = e.manifest "
            "WHERE e.status != 2 GROUP BY e.path")}
        batch = []
        for r in rows:
            p = canon(r[0])
            batch.append((p, _dir_of(p), basename(p), r[1], 1, r[2], r[3], r[4], 1 if r[0] in cur_paths else 0, r[5], 0 if r[5] else 1, n_snap.get(r[0], 0)))
        c.executemany(
            "INSERT OR REPLACE INTO paths (path,dir,name,kind,in_meta,size_meta,records,partition_key,live_current,live_any,deleted_only,snapshot_count) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", batch)
        # --- manifests, manifest lists, metadata files, statistics files
        meta_rows: dict[str, tuple[str, int | None, int]] = {}
        for m in c.execute("SELECT path, length FROM manifests"):
            meta_rows[canon(m[0])] = ("manifest", m[1], 0)
        for s in md.snapshots:
            if s.manifest_list:
                meta_rows[canon(s.manifest_list)] = ("manifest_list", None, 1 if s.snapshot_id == cur else 0)
        if md.metadata_location:
            meta_rows[canon(md.metadata_location)] = ("metadata", None, 1)
        for e in md.metadata_log:
            if e.get("metadata-file"):
                meta_rows.setdefault(canon(e["metadata-file"]), ("metadata", None, 0))
        for e in md.statistics:
            if e.get("statistics-path"):
                meta_rows[canon(e["statistics-path"])] = ("statistics", e.get("file-size-in-bytes"), 1)
        for e in md.partition_statistics:
            if e.get("statistics-path"):
                meta_rows[canon(e["statistics-path"])] = ("partition_statistics", e.get("file-size-in-bytes"), 1)
        meta_dir = (md.location.rstrip("/") + "/metadata/")
        meta_rows.setdefault(canon(meta_dir + "version-hint.text"), ("metadata", None, 1))
        hint_optional = canon(meta_dir + "version-hint.text")
        # live_current for manifests: member of the current snapshot's manifest list
        cur_manifests = {canon(m.path) for m in handle.manifests(cur)} if cur is not None else set()
        for p, (kind, size, is_cur) in meta_rows.items():
            live = 1 if (p in cur_manifests or (kind != "manifest" and is_cur)) else 0
            c.execute(
                "INSERT OR REPLACE INTO paths (path,dir,name,kind,in_meta,size_meta,live_current,live_any) VALUES (?,?,?,?,1,?,?,1)",
                (p, _dir_of(p), basename(p), kind, size, live))
        # --- storage listing
        if list_storage:
            loc = canon(md.location.rstrip("/"))
            prefixes = [loc, *(extra_prefixes or [])]
            n = 0
            try:
                for prefix in prefixes:
                    try:
                        storage.authorize(prefix)
                    except Exception:  # noqa: BLE001 - prefix not authorised: skip, reported as unlisted
                        continue
                    for obj in storage.list(prefix, recursive=True):
                        if cancel:
                            cancel()
                        p = canon(obj.path)
                        c.execute(
                            "INSERT INTO paths (path,dir,name,kind,in_storage,size_storage,mtime_ms) VALUES (?,?,?,?,1,?,?) "
                            "ON CONFLICT(path) DO UPDATE SET in_storage=1, size_storage=excluded.size_storage, mtime_ms=excluded.mtime_ms",
                            (p, _dir_of(p), basename(p), None, obj.size, obj.mtime_ms))
                        n += 1
                        if n % 5000 == 0 and progress:
                            progress(0.5 + min(0.45, n / max_objects * 0.45), f"Listed {n} objects")
                        if n >= max_objects:
                            info["listing_truncated"] = True
                            break
                info["listed"] = True
                info["objects"] = n
            except JobCancelled:
                raise
            except StorageError as exc:
                info["listing_error"] = exc.message
                info["hint"] = exc.hint
                c.execute("UPDATE paths SET in_storage = NULL")
        # --- classification
        outside_clause = "path NOT LIKE ? || '/%'"
        loc = canon(md.location.rstrip("/"))
        c.execute(f"UPDATE paths SET outside = 1 WHERE in_meta = 1 AND {outside_clause}", (loc,))
        # allow extra authorised prefixes to count as 'inside'
        for pre in extra_prefixes or []:
            c.execute("UPDATE paths SET outside = 0 WHERE outside = 1 AND path LIKE ? || '/%'", (canon(pre.rstrip('/')),))
        c.execute("UPDATE paths SET kind = 'data' WHERE kind IS NULL AND (path LIKE '%.parquet' OR path LIKE '%.orc')")
        c.execute("UPDATE paths SET kind = 'metadata' WHERE kind IS NULL AND path LIKE '%.metadata.json%'")
        c.execute("UPDATE paths SET kind = 'manifest_list' WHERE kind IS NULL AND name LIKE 'snap-%.avro'")
        c.execute("UPDATE paths SET kind = 'manifest' WHERE kind IS NULL AND name LIKE '%.avro'")
        c.execute("UPDATE paths SET kind = 'statistics' WHERE kind IS NULL AND (name LIKE '%.stats' OR name LIKE '%.puffin')")
        c.execute("UPDATE paths SET kind = 'other' WHERE kind IS NULL")
        if info["listed"]:
            c.execute("UPDATE paths SET in_storage = 0 WHERE in_storage IS NULL AND outside = 0")
            c.execute("UPDATE paths SET recent = 1 WHERE in_meta = 0 AND mtime_ms IS NOT NULL AND ? - mtime_ms < ?", (now, orphan_grace_ms))
        c.execute(
            "UPDATE paths SET role = CASE "
            " WHEN outside = 1 AND in_meta = 1 THEN 'outside_location' "
            " WHEN in_meta = 1 AND in_storage = 0 AND path != ? THEN 'missing' "
            " WHEN in_meta = 1 AND kind IN ('position_delete','equality_delete','deletion_vector') AND live_current = 1 THEN 'delete_file' "
            " WHEN in_meta = 1 AND kind IN ('metadata','manifest','manifest_list') THEN 'metadata_file' "
            " WHEN in_meta = 1 AND kind IN ('statistics','partition_statistics') THEN 'statistics_file' "
            " WHEN in_meta = 1 AND live_current = 1 THEN 'live' "
            " WHEN in_meta = 1 THEN 'historical' "
            " WHEN in_meta = 0 AND in_storage = 1 THEN 'orphan' "
            " ELSE 'unknown' END", (hint_optional,))
        c.execute("UPDATE paths SET role = 'metadata_file' WHERE path = ? AND role = 'missing'", (hint_optional,))
        c.execute("UPDATE paths SET in_meta = 0, role = NULL WHERE path = ? AND in_storage IS NOT 1 AND in_meta = 1", (hint_optional,))
        c.execute("DELETE FROM paths WHERE path = ? AND in_storage IS NOT 1", (hint_optional,))
        c.execute("INSERT OR REPLACE INTO meta VALUES ('paths_built_at', ?)", (str(now),))
        c.execute("INSERT OR REPLACE INTO meta VALUES ('paths_listed', ?)", ("1" if info["listed"] else "0",))
    if progress:
        progress(1.0, "Storage comparison ready")
    return info


def ensure_paths(handle: IcebergTableHandle, storage, **kw) -> dict[str, Any]:
    idx = handle.ensure_index()
    done = idx.scalar("SELECT v FROM meta WHERE k='paths_built_at'")
    if done and not kw.get("force"):
        return {"listed": idx.scalar("SELECT v FROM meta WHERE k='paths_listed'") == "1", "cached": True}
    kw.pop("force", None)
    handle.paths_info = build_paths(handle, storage, **kw)  # type: ignore[attr-defined]
    return handle.paths_info  # type: ignore[attr-defined]


MODE_FILTERS = {
    "metadata": "in_meta = 1",
    "storage": "in_storage = 1",
    "compare": "1=1",
}


def _filters(mode: str, role: str | None, kind: str | None, q: str | None) -> tuple[str, list[Any]]:
    clauses = [MODE_FILTERS.get(mode, "1=1")]
    args: list[Any] = []
    if role:
        roles = [r for r in role.split(",") if r]
        clauses.append(f"role IN ({','.join('?' * len(roles))})")
        args += roles
    if kind:
        kinds = [k for k in kind.split(",") if k]
        clauses.append(f"kind IN ({','.join('?' * len(kinds))})")
        args += kinds
    if q:
        clauses.append("path LIKE ? ESCAPE '\\'")
        args.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    return " AND ".join(clauses), args


def list_children(handle: IcebergTableHandle, *, mode: str = "compare", directory: str | None = None, role: str | None = None,
                  kind: str | None = None, q: str | None = None, offset: int = 0, limit: int = 200) -> dict[str, Any]:
    """Immediate children (folders first, then files) of ``directory``. Paginated."""
    idx = handle.ensure_index()
    base = canon((directory or handle.md.location).rstrip("/"))
    where, args = _filters(mode, role, kind, q)
    cut = len(base) + 2  # substr is 1-based, skip "<base>/"
    like = base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"
    rel = f"substr(path, {cut})"
    sql_dirs = (
        f"SELECT substr({rel}, 1, instr({rel}, '/') - 1) AS seg, COUNT(*) files, COALESCE(SUM(COALESCE(size_storage,size_meta)),0) bytes, "
        f"COALESCE(SUM(records),0) records, SUM(role='live') live, SUM(role='historical') historical, SUM(role='orphan') orphan, "
        f"SUM(role='missing') missing, SUM(role='delete_file') deletes, SUM(role='outside_location') outside "
        f"FROM paths WHERE path LIKE ? ESCAPE '\\' AND instr({rel}, '/') > 0 AND {where} GROUP BY seg ORDER BY seg")
    sql_files = (f"SELECT * FROM paths WHERE path LIKE ? ESCAPE '\\' AND instr({rel}, '/') = 0 AND {where} ORDER BY name")
    dirs = idx.rows(sql_dirs, [like, *args])
    total_dirs = len(dirs)
    out_dirs = dirs[offset: offset + limit]
    remaining = max(0, limit - len(out_dirs))
    file_offset = max(0, offset - total_dirs)
    total_files = idx.scalar(f"SELECT COUNT(*) FROM paths WHERE path LIKE ? ESCAPE '\\' AND instr({rel}, '/') = 0 AND {where}", [like, *args])
    files = idx.rows(sql_files + " LIMIT ? OFFSET ?", [like, *args, remaining, file_offset]) if remaining else []
    nodes = []
    for d in out_dirs:
        files_n = d["files"]
        nodes.append({
            "type": "folder", "name": d["seg"], "path": f"{base}/{d['seg']}", "file_count": files_n, "total_bytes": d["bytes"],
            "total_rows": d["records"] or None, "avg_file_bytes": (d["bytes"] / files_n) if files_n else 0, "live": d["live"],
            "historical": d["historical"], "orphan": d["orphan"], "missing": d["missing"], "delete_files": d["deletes"], "outside": d["outside"],
        })
    for f in files:
        nodes.append({
            "type": "file", "name": f["name"], "path": f["path"], "kind": f["kind"], "role": f["role"],
            "size": f["size_storage"] if f["size_storage"] is not None else f["size_meta"], "records": f["records"],
            "in_metadata": bool(f["in_meta"]), "in_storage": None if f["in_storage"] is None else bool(f["in_storage"]),
            "partition": f["partition_key"] or None, "snapshot_count": f["snapshot_count"], "recent": bool(f["recent"]),
            "mtime_ms": f["mtime_ms"],
        })
    return {"directory": base, "mode": mode, "total": total_dirs + total_files, "offset": offset, "limit": limit, "nodes": nodes}


def summary(handle: IcebergTableHandle) -> dict[str, Any]:
    idx = handle.ensure_index()
    rows = idx.rows(
        "SELECT role, kind, COUNT(*) files, COALESCE(SUM(COALESCE(size_storage,size_meta)),0) bytes FROM paths GROUP BY role, kind ORDER BY role")
    by_role: dict[str, dict[str, Any]] = {}
    for r in rows:
        b = by_role.setdefault(r["role"] or "unknown", {"files": 0, "bytes": 0, "kinds": {}})
        b["files"] += r["files"]
        b["bytes"] += r["bytes"]
        b["kinds"][r["kind"]] = r["files"]
    outside = idx.rows("SELECT path FROM paths WHERE role = 'outside_location' LIMIT 25")
    return {"by_role": by_role, "listed": idx.scalar("SELECT v FROM meta WHERE k='paths_listed'") == "1",
            "outside_location_examples": [o["path"] for o in outside]}


def treemap(handle: IcebergTableHandle, *, depth: int = 3, max_children: int = 40, mode: str = "compare", role: str | None = None) -> dict[str, Any]:
    """Nested folder aggregate for treemap/sunburst visualisations (top-N children per level by bytes)."""
    idx = handle.ensure_index()
    root = canon(handle.md.location.rstrip("/"))
    where, args = _filters(mode, role, None, None)
    like = root.replace("%", "\\%").replace("_", "\\_") + "/%"

    def node(prefix: str, level: int) -> dict[str, Any]:
        cut = len(prefix) + 2
        rel = f"substr(path, {cut})"
        lk = prefix.replace("%", "\\%").replace("_", "\\_") + "/%"
        totals = idx.rows(f"SELECT COUNT(*) files, COALESCE(SUM(COALESCE(size_storage,size_meta)),0) bytes FROM paths WHERE path LIKE ? ESCAPE '\\' AND {where}", [lk, *args])[0]
        out: dict[str, Any] = {"name": basename(prefix) or prefix, "path": prefix, "files": totals["files"], "bytes": totals["bytes"], "children": []}
        if level >= depth:
            return out
        kids = idx.rows(
            f"SELECT substr({rel}, 1, CASE WHEN instr({rel}, '/') > 0 THEN instr({rel}, '/') - 1 ELSE length({rel}) END) seg, "
            f"instr({rel}, '/') > 0 AS is_dir, COUNT(*) files, COALESCE(SUM(COALESCE(size_storage,size_meta)),0) bytes, "
            f"SUM(role='orphan') orphan, SUM(role='missing') missing FROM paths WHERE path LIKE ? ESCAPE '\\' AND {where} "
            f"GROUP BY seg, is_dir ORDER BY bytes DESC LIMIT ?", [lk, *args, max_children])
        for k in kids:
            if k["is_dir"]:
                out["children"].append(node(f"{prefix}/{k['seg']}", level + 1))
            else:
                out["children"].append({"name": k["seg"], "path": f"{prefix}/{k['seg']}", "files": 1, "bytes": k["bytes"], "children": [],
                                        "orphan": k["orphan"], "missing": k["missing"]})
        return out

    _ = like
    return node(root, 0)


def partition_groups(handle: IcebergTableHandle, snapshot_id: int | None, offset: int = 0, limit: int = 100) -> dict[str, Any]:
    idx = handle.ensure_index()
    from otflens.formats.iceberg.index import FileFilter

    groups, total = idx.group_stats(snapshot_id, "partition", FileFilter(file_type=["data"]), offset=offset, limit=limit)
    return {"snapshot_id": snapshot_id, "total": total, "groups": groups}


def storage_ready(handle: IcebergTableHandle) -> bool:
    idx = handle.index()
    return idx.is_built() and idx.scalar("SELECT v FROM meta WHERE k='paths_built_at'") is not None


def authorised_outside(handle: IcebergTableHandle, storage) -> list[dict[str, Any]]:
    """Existence check for metadata-referenced files outside the table location that the connection may read."""
    idx = handle.ensure_index()
    out = []
    for r in idx.rows("SELECT path FROM paths WHERE role = 'outside_location' LIMIT 500"):
        try:
            storage.authorize(r["path"])
        except Exception:  # noqa: BLE001
            out.append({"path": r["path"], "exists": None, "reason": "not authorised by this connection"})
            continue
        out.append({"path": r["path"], "exists": storage.exists(r["path"])})
    return out


__all__ = ["build_paths", "ensure_paths", "list_children", "summary", "treemap", "partition_groups", "FileRole", "normalize_uri", "prefix_contains"]
