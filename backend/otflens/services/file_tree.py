"""Physical lineage tree: metadata.json -> manifest list -> manifests -> data / delete files.

Every level is read lazily and paginated, straight from the files that actually reference each other. Counts on manifest
nodes come from the manifest list; file nodes are streamed from the manifest (nothing is held for the whole table).
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from typing import Any

from otflens.domain.models import FileType, MetadataNode
from otflens.errors import NotFound
from otflens.formats.iceberg.manifests import ManifestReader, entry_to_fileref
from otflens.formats.iceberg.metadata import metadata_file_version
from otflens.formats.iceberg.plugin import IcebergTableHandle
from otflens.storage.paths import basename


def _iso(ms: int | None) -> str | None:
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat() if ms else None


def _page(nodes: list[MetadataNode], total: int, offset: int, limit: int, snapshot_id: str | None) -> dict[str, Any]:
    return {"nodes": [n.model_dump(mode="json") for n in nodes], "total": total, "offset": offset, "limit": limit,
            "has_more": offset + len(nodes) < total, "snapshot_id": snapshot_id}


def children(handle: IcebergTableHandle, node_id: str | None, snapshot_id: str | None, offset: int = 0, limit: int = 100) -> dict[str, Any]:
    md = handle.md
    snap = handle.resolve_snapshot(snapshot_id)
    sid = str(snap.snapshot_id) if snap else None

    if node_id in (None, "root"):
        root = MetadataNode(
            id="meta", label=basename(md.metadata_location or "metadata.json"), kind="metadata-file", path=md.metadata_location,
            has_children=snap is not None, count=1 if snap else 0,
            badges=[f"v{md.format_version}", f"metadata version {metadata_file_version(md.metadata_location or '')}"] if metadata_file_version(md.metadata_location or "") is not None else [f"v{md.format_version}"],
            attrs={"format_version": md.format_version, "snapshots": len(md.snapshots), "current_snapshot_id": str(md.current_snapshot_id) if md.current_snapshot_id is not None else None,
                   "last_updated": _iso(md.last_updated_ms), "location": md.location, "viewing_snapshot": sid})
        return _page([root], 1, 0, limit, sid)

    if node_id == "meta":
        if snap is None:
            return _page([], 0, offset, limit, sid)
        infos = handle.manifests(snap.snapshot_id)
        label = basename(snap.manifest_list) if snap.manifest_list else "inline manifests (format v1)"
        node = MetadataNode(
            id=f"ml:{snap.snapshot_id}", label=label, kind="manifest-list", path=snap.manifest_list, has_children=bool(infos), count=len(infos),
            badges=[f"snapshot {snap.snapshot_id}", snap.summary.get("operation", "")],
            attrs={"snapshot_id": str(snap.snapshot_id), "timestamp": _iso(snap.timestamp_ms), "operation": snap.summary.get("operation"),
                   "manifests": len(infos), "data_manifests": sum(1 for m in infos if m.content == 0), "delete_manifests": sum(1 for m in infos if m.content == 1),
                   "total_records": snap.summary_int("total-records"), "total_bytes": snap.summary_int("total-files-size")})
        node.badges = [b for b in node.badges if b]
        return _page([node], 1, 0, limit, sid)

    kind, _, rest = node_id.partition(":")
    if kind == "ml":
        s = handle.resolve_snapshot(rest)
        assert s is not None
        infos = handle.manifests(s.snapshot_id)
        nodes = []
        for i, m in list(enumerate(infos))[offset: offset + limit]:
            badges = [m.content_name]
            if m.deleted_files_count:
                badges.append(f"{m.deleted_files_count} deleted")
            nodes.append(MetadataNode(
                id=f"mf:{s.snapshot_id}:{i}", label=basename(m.path), kind="manifest" if m.content == 0 else "delete-manifest", path=m.path,
                has_children=bool(m.entry_count), count=m.entry_count, badges=badges,
                attrs={"index": i, "snapshot_id": str(s.snapshot_id), "content": m.content_name, "partition_spec_id": m.partition_spec_id, "size": m.length,
                       "added_files": m.added_files_count, "existing_files": m.existing_files_count, "deleted_files": m.deleted_files_count,
                       "added_rows": m.added_rows_count, "existing_rows": m.existing_rows_count, "deleted_rows": m.deleted_rows_count,
                       "sequence_number": m.sequence_number, "added_in_snapshot": str(m.added_snapshot_id) if m.added_snapshot_id is not None else None}))
        return _page(nodes, len(infos), offset, limit, sid)

    if kind == "mf":
        sid_s, _, idx_s = rest.partition(":")
        s = handle.resolve_snapshot(sid_s)
        assert s is not None
        infos = handle.manifests(s.snapshot_id)
        try:
            m = infos[int(idx_s)]
        except (ValueError, IndexError) as exc:
            raise NotFound(f"Manifest {idx_s} does not exist in snapshot {sid_s}") from exc
        ft = handle.field_types()
        reader = ManifestReader(handle.storage, m)
        nodes = []
        for e in itertools.islice(reader.iter_entries(), offset, offset + limit):
            ref = entry_to_fileref(e, m, field_types=ft, include_stats=False)
            is_delete = ref.file_type != FileType.DATA
            nodes.append(MetadataNode(
                id=f"file:{s.snapshot_id}:{idx_s}:{ref.path}", label=basename(ref.path), kind="delete-file" if is_delete else "data-file", path=ref.path,
                badges=[b for b in (ref.status.value if ref.status else "", ref.content_type or "") if b],
                attrs={"size": ref.size_bytes, "records": ref.record_count, "partition": ref.partition, "format": ref.file_format, "status": ref.status.value if ref.status else None,
                       "sequence_number": ref.sequence_number, "added_in_snapshot": ref.snapshot_id, "referenced_data_file": ref.referenced_data_file,
                       "file_type": ref.file_type.value, "manifest": m.path}))
        return _page(nodes, m.entry_count or 0, offset, limit, sid)

    raise NotFound(f"Unknown file-tree node '{node_id}'")


def layout_graph(handle: IcebergTableHandle, *, max_snapshots: int = 6, metadata_versions: int = 3, max_manifests: int = 30) -> dict[str, Any]:
    """Graph for the architecture diagram: catalog pointer -> metadata files (with their snapshots) -> manifest lists -> manifests -> data-file stacks.

    Previous metadata files come from the metadata log and are read (bounded) to show which snapshots each version contained; a log entry whose
    file no longer exists is flagged ``missing``. Manifest lists and manifests are shared by reference exactly as in storage, so a manifest used
    by several snapshots has several incoming edges. File counts come from the manifest-list counters; the data format is read from the first
    entry of each manifest.
    """
    from otflens.formats.iceberg.manifests import ManifestInfo, read_manifest_list
    from otflens.formats.iceberg.metadata import SnapshotMeta, parse_metadata_bytes

    md = handle.md
    max_snapshots = max(1, min(max_snapshots, 12))
    metadata_versions = max(1, min(metadata_versions, 5))
    errors: list[str] = []

    # ---- metadata files: current first, then previous versions newest -> oldest
    files: list[dict[str, Any]] = [{"path": md.metadata_location, "raw": "metadata-json", "snaps": {s.snapshot_id: s for s in md.snapshots}, "current": True, "missing": False,
                                    "timestamp_ms": md.last_updated_ms}]
    for index in reversed(range(len(md.metadata_log))):
        if len(files) >= metadata_versions:
            break
        log_entry = md.metadata_log[index]
        p = log_entry.get("metadata-file")
        item: dict[str, Any] = {"path": p, "raw": f"metalog:{index}", "snaps": {}, "current": False, "missing": False, "timestamp_ms": log_entry.get("timestamp-ms")}
        try:
            if not isinstance(p, str) or not p:
                raise ValueError("Metadata log entry has no valid file path")
            old = parse_metadata_bytes(handle.storage.read_all(p, max_bytes=64 * 1024 * 1024), p)
            item["snaps"] = {s.snapshot_id: s for s in old.snapshots}
        except Exception as exc:  # noqa: BLE001 - shown as a missing/unreadable previous version, never fatal
            item["missing"] = True
            errors.append(f"{basename(p or '')}: {getattr(exc, 'message', type(exc).__name__)}")
        files.append(item)

    # ---- snapshots to draw: newest first across everything the shown metadata files contain
    pool: dict[int, SnapshotMeta] = {}
    for f in files:
        pool.update(f["snaps"])
    shown = sorted(pool.values(), key=lambda s: (s.timestamp_ms, s.snapshot_id), reverse=True)[:max_snapshots]
    shown_ids = {s.snapshot_id for s in shown}
    snapshots_truncated = len(pool) > len(shown)

    nodes_md: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    ordinal = {s.snapshot_id: i for i, s in enumerate(sorted(pool.values(), key=lambda s: (s.timestamp_ms, s.snapshot_id)))}  # s0 = oldest known snapshot
    for i, f in enumerate(files):
        mid = f"mdf:{i}"
        circles = [{"id": f"snap:{i}:{s.snapshot_id}", "snapshot_id": str(s.snapshot_id), "ordinal": ordinal[s.snapshot_id], "operation": s.summary.get("operation"),
                    "timestamp_ms": s.timestamp_ms,
                    "is_current": s.snapshot_id == md.current_snapshot_id,
                    "refs": [n for n, r in md.refs.items() if r.get("snapshot-id") == s.snapshot_id]}
                   for s in sorted(f["snaps"].values(), key=lambda s: (s.timestamp_ms, s.snapshot_id)) if s.snapshot_id in shown_ids]
        nodes_md.append({"id": mid, "path": f["path"], "raw": f["raw"], "name": basename(f["path"] or ""), "version": metadata_file_version(f["path"] or ""), "current": f["current"],
                         "missing": f["missing"], "timestamp_ms": f["timestamp_ms"], "snapshot_count": len(f["snaps"]), "snapshots": circles})

    # ---- manifest lists and manifests (shared by reference)
    lists: list[dict[str, Any]] = []
    manifests: dict[str, dict[str, Any]] = {}
    manifests_truncated = False
    for s in sorted(shown, key=lambda s: (s.timestamp_ms, s.snapshot_id)):
        lid = f"ml:{s.snapshot_id}"
        node: dict[str, Any] = {"id": lid, "snapshot_id": str(s.snapshot_id), "path": s.manifest_list, "name": basename(s.manifest_list) if s.manifest_list else "inline manifests (v1)",
                                "operation": s.summary.get("operation"), "timestamp_ms": s.timestamp_ms, "manifests": 0, "readable": True, "error": None}
        try:
            if md.snapshot(s.snapshot_id) is not None:
                infos: list[ManifestInfo] = handle.manifests(s.snapshot_id)
            else:  # snapshot only present in an older metadata file
                infos = read_manifest_list(handle.storage, s.manifest_list, s.snapshot_id) if s.manifest_list else []
        except Exception as exc:  # noqa: BLE001 - an unreadable manifest list is drawn as such
            node.update(readable=False, error=getattr(exc, "message", type(exc).__name__))
            infos = []
        node["manifests"] = len(infos)
        lists.append(node)
        for pos, m in enumerate(infos):
            entry = manifests.get(m.path)
            if entry is None:
                if len(manifests) >= max_manifests:
                    manifests_truncated = True
                    continue
                live = (m.added_files_count or 0) + (m.existing_files_count or 0)
                entry = manifests[m.path] = {
                    "id": f"mf:{len(manifests)}", "path": m.path, "name": basename(m.path), "content": m.content_name, "spec_id": m.partition_spec_id, "size": m.length,
                    "added_files": m.added_files_count, "existing_files": m.existing_files_count, "deleted_files": m.deleted_files_count, "live_files": live,
                    "live_rows": (m.added_rows_count or 0) + (m.existing_rows_count or 0), "sequence_number": m.sequence_number, "used_by": [], "formats": [], "readable": True,
                    "raw": f"manifest:{s.snapshot_id}:{pos}" if md.snapshot(s.snapshot_id) is not None else None}
            entry["used_by"].append(str(s.snapshot_id))
            edges.append({"from": lid, "to": entry["id"], "kind": "list-manifest"})

    # ---- data-file stacks: data format sampled from the first entry of each manifest
    stacks: list[dict[str, Any]] = []
    ft = handle.field_types()
    for mf in manifests.values():
        info = ManifestInfo(path=mf["path"], length=mf["size"], partition_spec_id=mf["spec_id"], content=1 if mf["content"] == "deletes" else 0, sequence_number=mf["sequence_number"],
                            min_sequence_number=None, added_snapshot_id=None, added_files_count=None, existing_files_count=None, deleted_files_count=None,
                            added_rows_count=None, existing_rows_count=None, deleted_rows_count=None)
        try:
            first = next(iter(ManifestReader(handle.storage, info).iter_entries()), None)
            if first is not None:
                ref = entry_to_fileref(first, info, field_types=ft, include_stats=False)
                mf["formats"] = [ref.file_format] if ref.file_format else []
        except Exception as exc:  # noqa: BLE001
            mf["readable"] = False
            errors.append(f"{mf['name']}: {getattr(exc, 'message', type(exc).__name__)}")
        sid = f"ds:{mf['id']}"
        stacks.append({"id": sid, "manifest_id": mf["id"], "kind": "delete" if mf["content"] == "deletes" else "data", "files": mf["live_files"], "rows": mf["live_rows"],
                       "deleted_entries": mf["deleted_files"], "formats": mf["formats"], "readable": mf["readable"]})
        edges.append({"from": mf["id"], "to": sid, "kind": "manifest-files"})

    # ---- remaining edges: catalog -> current metadata file, snapshot circle -> manifest list
    edges.insert(0, {"from": "catalog", "to": "mdf:0", "kind": "catalog"})
    for n in nodes_md:
        for c in n["snapshots"]:
            edges.append({"from": c["id"], "to": f"ml:{c['snapshot_id']}", "kind": "snapshot-list"})
    return {
        "catalog": {"id": "catalog", "label": "Catalog pointer", "metadata_location": md.metadata_location},
        "metadata_files": nodes_md, "manifest_lists": lists, "manifests": list(manifests.values()), "data_stacks": stacks, "edges": edges,
        "formats": sorted({f for m in manifests.values() for f in m["formats"]}),
        "truncated": {"snapshots": snapshots_truncated, "manifests": manifests_truncated, "total_snapshots": len(pool)}, "errors": errors[:10],
        "format_version": md.format_version,
    }
