"""Apache Hudi extension contract: maps the .hoodie timeline and commit metadata into the shared domain model.

Registered as ``contract-only``; see formats/delta.py for the same rationale.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

from otflens.domain.models import (
    EntryStatus,
    FieldChange,
    FileRef,
    FileRole,
    FileType,
    MetadataNode,
    Table,
    TableCapabilities,
    TableFormat,
    Version,
)
from otflens.errors import MetadataError
from otflens.plugins.base import DetectionResult, FormatPlugin, TableHandle
from otflens.storage.base import AuthorizedStorage
from otflens.storage.paths import basename, join_uri

INSTANT = re.compile(r"^(\d{14,17})(?:_\d+_\d+)?\.(commit|deltacommit|replacecommit|clean|rollback|savepoint|compaction|clustering|indexing)(\.inflight|\.requested)?$")
COMPLETED = {"commit", "deltacommit", "replacecommit"}


def parse_properties(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


class HudiTableHandle(TableHandle):
    format = TableFormat.HUDI

    def __init__(self, location: str, props: dict[str, str], instants: list[dict[str, Any]]):
        self.location, self.props, self.instants = location, props, instants

    def table(self) -> Table:
        vs = self.list_versions()
        return Table(ident=self.location, name=self.props.get("hoodie.table.name", basename(self.location)), format=TableFormat.HUDI,
                     format_version=int(self.props.get("hoodie.table.version", 0) or 0), location=self.location,
                     current_version_id=vs[-1].version_id if vs else None, properties=self.props, version_count=len(vs), capabilities=self.capabilities())

    def capabilities(self) -> TableCapabilities:
        return TableCapabilities(format=TableFormat.HUDI, format_version=int(self.props.get("hoodie.table.version", 0) or 0),
                                 partition_transforms=["identity"] if self.props.get("hoodie.table.partition.fields") else [], supports=["snapshots", "files"])

    def list_versions(self) -> list[Version]:
        out = []
        for i in self.instants:
            if i["action"] in COMPLETED and not i["state"]:
                stats = [w for ws in (i["metadata"].get("partitionToWriteStats") or {}).values() for w in ws]
                out.append(Version(version_id=i["time"], parent_id=None, timestamp_ms=0, operation=i["action"], added_files=len(stats),
                                   added_records=sum(w.get("numWrites", 0) for w in stats), total_bytes=sum(w.get("totalWriteBytes", 0) for w in stats)))
        for k, v in enumerate(out):
            v.parent_id = out[k - 1].version_id if k else None
        return out

    def schema_history(self) -> list[FieldChange]:
        return []

    def list_files(self, version_id: str | None = None) -> Iterator[FileRef]:
        for i in self.instants:
            if i["action"] not in COMPLETED or i["state"] or (version_id and i["time"] > version_id):
                continue
            for part, stats in (i["metadata"].get("partitionToWriteStats") or {}).items():
                for w in stats:
                    yield FileRef(path=join_uri(self.location, w["path"]), file_type=FileType.DATA, role=FileRole.LIVE, size_bytes=w.get("totalWriteBytes"),
                                  record_count=w.get("numWrites"), file_format="PARQUET", content_type="data", status=EntryStatus.ADDED, partition={"partition_path": part},
                                  snapshot_id=i["time"])

    def logical_tree(self, node_id: str | None = None, *, offset: int = 0, limit: int = 200) -> list[MetadataNode]:
        if node_id in (None, "root"):
            return [MetadataNode(id=".hoodie", label=".hoodie", kind="timeline", has_children=True, count=len(self.instants))]
        return [MetadataNode(id=f"instant:{i['time']}", label=f"{i['time']}.{i['action']}{i['state']}", kind="instant") for i in self.instants][offset: offset + limit]

    def classify_path(self, path: str) -> FileType:
        return FileType.METADATA if ".hoodie" in path else (FileType.DATA if path.endswith((".parquet", ".log")) else FileType.OTHER)

    def raw_metadata(self) -> dict[str, Any]:
        return {"hoodie.properties": self.props, "timeline": [{k: v for k, v in i.items() if k != "metadata"} for i in self.instants]}


class HudiPlugin(FormatPlugin):
    format = TableFormat.HUDI
    display_name = "Apache Hudi"
    status = "contract-only"

    def detect(self, storage: AuthorizedStorage, location: str) -> DetectionResult | None:
        try:
            ok = storage.exists(join_uri(location, ".hoodie", "hoodie.properties"))
        except Exception:  # noqa: BLE001
            return None
        return DetectionResult(TableFormat.HUDI, location=location.rstrip("/")) if ok else None

    def load_table(self, storage, location, *, metadata_location=None, ident=None) -> HudiTableHandle:
        hoodie = join_uri(location, ".hoodie")
        props_path = join_uri(hoodie, "hoodie.properties")
        if not storage.exists(props_path):
            raise MetadataError(f"No hoodie.properties under {hoodie}")
        props = parse_properties(storage.read_all(props_path).decode())
        instants = []
        for obj in storage.list(hoodie, recursive=False):
            m = INSTANT.match(basename(obj.path))
            if not m:
                continue
            meta: dict[str, Any] = {}
            if m.group(2) in COMPLETED and not m.group(3):
                raw = storage.read_all(obj.path).decode() or "{}"
                meta = json.loads(raw)
            instants.append({"time": m.group(1), "action": m.group(2), "state": m.group(3) or "", "metadata": meta})
        instants.sort(key=lambda i: str(i["time"]))
        return HudiTableHandle(location.rstrip("/"), props, instants)
